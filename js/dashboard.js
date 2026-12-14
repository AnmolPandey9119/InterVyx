// Auth check
if (!authToken) window.location.href = '/auth';

// Escapes user-controlled text before it's interpolated into innerHTML
// — needed anywhere a custom-typed role or backend-forwarded reason
// text is rendered as HTML.
function escapeHtml(str) {
  const div = document.createElement('div');
  div.textContent = str ?? '';
  return div.innerHTML;
}

// Deep-link from /interview's "View Plans" button when the free-trial
// quota was exceeded — jump straight to Payment & Subscription instead
// of leaving the user to find it themselves.
if (new URLSearchParams(window.location.search).get('openPayment') === '1') {
  window.addEventListener('DOMContentLoaded', () => {
    openBigPanel();
    switchTab('paymentPage', document.querySelector('.sidebar-link[data-page="paymentPage"]'));
  });
}

// Latest /api/dashboard stats, set by loadDashboard(). null until the first
// successful load — treated as "don't know yet" so we never wrongly block a
// click before the data has arrived. dashAccess = stats.access, i.e. whether
// the NEXT interview is allowed and, if not, why (organization plan →
// individual plan → free trial; same check the backend enforces).
let dashStats = null;
let dashAccess = null;

// ────────────────────────────────────────────
// "+ New Interview" pre-check — runs BEFORE navigating to the setup
// form, so a user who has hit their limit finds out immediately
// instead of after filling in the whole form and clicking
// "Begin Interview". The backend still enforces this independently
// on POST /api/interviews — this is purely a faster, friendlier
// heads-up on the frontend.
// ────────────────────────────────────────────
function handleNewInterviewClick() {
  // Not loaded yet, or allowed → go ahead (the backend re-checks anyway).
  if (!dashAccess || dashAccess.can_start) {
    window.location.href = '/interview';
    return;
  }
  showLimitModal(dashAccess.blocked_reason, dashAccess.message);
}

function showLimitModal(kind, message) {
  const icon  = document.getElementById('limitModalIcon');
  const title = document.getElementById('limitModalTitle');
  const sub   = document.getElementById('limitModalSub');

  if (kind === 'plan_expired') {
    icon.textContent = '⏳';
    title.textContent = 'Your plan has expired';
    sub.textContent = message || 'Your subscription has ended. Please renew a plan to continue taking interviews.';
  } else if (kind === 'plan_quota_exceeded') {
    icon.textContent = '🎟️';
    title.textContent = 'Plan interviews used up';
    sub.textContent = message || "You've used all the interviews in your plan. Buy another plan to continue.";
  } else if (kind === 'org_quota_exceeded') {
    icon.textContent = '🏢';
    title.textContent = 'Organization interviews used up';
    sub.textContent = message || "You've used all the interviews of your organization plan.";
  } else if (kind === 'org_expired') {
    icon.textContent = '🏢';
    title.textContent = 'Organization plan expired';
    sub.textContent = message || 'Your organization plan has expired. Please contact your organization admin.';
  } else {
    icon.textContent = '🔒';
    title.textContent = 'Free interviews used up';
    sub.textContent = message || "You've used all 2 free interviews. Please purchase a plan to continue.";
  }

  document.getElementById('limitModalBackdrop').classList.add('open');
}

function closeLimitModal() {
  document.getElementById('limitModalBackdrop').classList.remove('open');
}

function goToPlansFromLimitModal() {
  closeLimitModal();
  openBigPanel();
  switchTab('paymentPage', document.querySelector('.sidebar-link[data-page="paymentPage"]'));
}

function handleLogout() {
  authToken = null;
  currentUser = null;
  localStorage.removeItem('hv_token');
  localStorage.removeItem('hv_user');
  window.location.href = '/auth';
}

// ────────────────────────────────────────────
// MINI DROPDOWN (Google-style, opens from avatar)
// ────────────────────────────────────────────
function toggleMiniDropdown() {
  document.getElementById('miniDropdown').classList.toggle('open');
}

document.addEventListener('click', (e) => {
  const widget = document.getElementById('profileWidget');
  if (widget && !widget.contains(e.target)) {
    document.getElementById('miniDropdown').classList.remove('open');
  }
});

// ────────────────────────────────────────────
// BIG ACCOUNT-MANAGEMENT PANEL
// ────────────────────────────────────────────
function openBigPanel() {
  document.getElementById('miniDropdown').classList.remove('open');
  document.getElementById('accountBackdrop').classList.add('open');
  document.getElementById('accountBigPanel').classList.add('open');
  switchTab('personalInfoPage', document.querySelector('.sidebar-link[data-page="personalInfoPage"]'));
  document.body.style.overflow = 'hidden';
}

function closeBigPanel() {
  document.getElementById('accountBackdrop').classList.remove('open');
  document.getElementById('accountBigPanel').classList.remove('open');
  document.body.style.overflow = '';
}

document.addEventListener('keydown', (e) => {
  if (e.key === 'Escape') {
    document.getElementById('miniDropdown').classList.remove('open');
    closeBigPanel();
  }
});

// ────────────────────────────────────────────
// TAB SWITCHING (sidebar navigation inside the big panel)
// ────────────────────────────────────────────
function switchTab(pageId, btnEl) {
  document.querySelectorAll('.page').forEach(p => p.classList.remove('active'));
  document.getElementById(pageId).classList.add('active');
  document.querySelectorAll('.sidebar-link[data-page]').forEach(l => l.classList.remove('active'));
  if (btnEl) btnEl.classList.add('active');
}

// ────────────────────────────────────────────
// Toast notifications
// ────────────────────────────────────────────
let toastTimer = null;
function showToast(message, isError) {
  const toast = document.getElementById('hvToast');
  toast.textContent = message;
  toast.classList.toggle('error', !!isError);
  toast.classList.add('show');
  clearTimeout(toastTimer);
  toastTimer = setTimeout(() => toast.classList.remove('show'), isError ? 3500 : 2500);
}
function showComingSoon(feature) {
  showToast(`${feature} is coming soon 🚧`, false);
}

// ────────────────────────────────────────────
// PAYMENT — Razorpay checkout for Weekly/Monthly plans
// ────────────────────────────────────────────
const PLAN_LABELS = { weekly: 'Weekly Plan (₹149 · 15 interviews)', monthly: 'Monthly Plan (₹499 · 60 interviews)' };

// ── Coupons ──────────────────────────────────────────────
// The browser only sends the CODE; the server works out the real price.
const BASE_PRICE = { weekly: 149, monthly: 499 };
let appliedCoupon = null;   // { code, percent_off, prices: { weekly: {...}, monthly: {...} } }

const inr = (paise) => '₹' + (paise / 100).toLocaleString('en-IN', { minimumFractionDigits: paise % 100 ? 2 : 0, maximumFractionDigits: 2 });

function setCouponMsg(text, kind) {
  const el = document.getElementById('couponMsg');
  el.textContent = text || '';
  el.className = 'coupon-msg' + (kind ? ' ' + kind : '');
}

function renderPlanPrices() {
  for (const plan of ['weekly', 'monthly']) {
    const priceEl = document.getElementById(plan + 'Price');
    const saveEl = document.getElementById(plan + 'Save');
    const p = appliedCoupon && appliedCoupon.prices[plan];
    if (p) {
      priceEl.innerHTML = `<span class="plan-price-old">${inr(p.original_paise)}</span>${p.free ? 'FREE' : inr(p.final_paise)}`;
      saveEl.textContent = `${p.percent_off}% off`;
      saveEl.style.display = 'block';
    } else {
      priceEl.textContent = '₹' + BASE_PRICE[plan];
      saveEl.style.display = 'none';
    }
  }
}

async function applyCoupon() {
  const code = document.getElementById('couponInput').value.trim();
  if (!code) { setCouponMsg('Enter a coupon code.', 'err'); return; }
  const btn = document.getElementById('couponApplyBtn');
  btn.disabled = true;
  const results = {};
  let firstError = null;
  try {
    // Check both plans: a coupon may be limited to just one of them.
    for (const plan of ['weekly', 'monthly']) {
      const res = await fetch(`${BACKEND_URL}/api/payments/validate-coupon`, {
        method: 'POST',
        headers: { 'Content-Type': 'application/json', 'Authorization': `Bearer ${authToken}` },
        body: JSON.stringify({ plan, code })
      });
      const data = await res.json().catch(() => ({}));
      if (res.ok) results[plan] = data;
      else if (!firstError) firstError = data.detail || 'Could not apply this coupon.';
    }
  } catch (e) {
    firstError = 'Network error. Please try again.';
  }
  btn.disabled = false;

  const plans = Object.keys(results);
  if (!plans.length) {
    appliedCoupon = null; renderPlanPrices();
    document.getElementById('couponRemoveBtn').classList.add('hidden');
    setCouponMsg(firstError || 'This coupon code is not valid.', 'err');
    return;
  }
  const first = results[plans[0]];
  appliedCoupon = { code: first.code, percent_off: first.percent_off, prices: {} };
  plans.forEach(p => { appliedCoupon.prices[p] = { ...results[p] }; });
  renderPlanPrices();
  document.getElementById('couponInput').value = first.code;
  document.getElementById('couponInput').disabled = true;
  btn.classList.add('hidden');
  document.getElementById('couponRemoveBtn').classList.remove('hidden');
  const only = plans.length === 1 ? ` (valid for the ${plans[0]} plan only)` : '';
  setCouponMsg(`Coupon ${first.code} applied — ${first.percent_off}% off${only}.`, 'ok');
}

function removeCoupon() {
  appliedCoupon = null;
  const input = document.getElementById('couponInput');
  input.value = ''; input.disabled = false;
  document.getElementById('couponApplyBtn').classList.remove('hidden');
  document.getElementById('couponRemoveBtn').classList.add('hidden');
  setCouponMsg('');
  renderPlanPrices();
}

async function startCheckout(plan, btnEl) {
  if (btnEl) { btnEl.disabled = true; btnEl.dataset.originalText = btnEl.textContent; btnEl.textContent = 'Please wait…'; }

  try {
    // 1. Ask our backend to create a Razorpay order for this plan.
    const orderRes = await fetch(`${BACKEND_URL}/api/payments/create-order`, {
      method: 'POST',
      headers: {
        'Content-Type': 'application/json',
        'Authorization': `Bearer ${authToken}`
      },
      body: JSON.stringify({ plan, coupon: (appliedCoupon && appliedCoupon.prices[plan]) ? appliedCoupon.code : undefined })
    });
    if (!orderRes.ok) {
      const err = await orderRes.json().catch(() => ({}));
      throw new Error(err.detail || 'Could not start checkout. Please try again.');
    }
    const order = await orderRes.json();

    // 100% off coupon: the server already activated the plan — no payment popup.
    if (order.free) {
      if (currentUser) {
        currentUser.subscription_plan = order.plan;
        currentUser.subscription_active_until = order.subscription_active_until;
        localStorage.setItem('hv_user', JSON.stringify(currentUser));
        renderSubscriptionStatus(currentUser);
      }
      removeCoupon();
      loadPaymentHistory();
      loadDashboard();
      showToast(`${PLAN_LABELS[plan]} activated with your coupon! 🎉`, false);
      if (btnEl) { btnEl.disabled = false; btnEl.textContent = btnEl.dataset.originalText; }
      return;
    }

    // 2. Open Razorpay's Checkout popup with that order.
    const options = {
      key: order.key_id,
      amount: order.amount,
      currency: order.currency,
      name: 'Intervyx',
      description: order.plan_label,
      order_id: order.order_id,
      prefill: {
        name: currentUser?.name || '',
        email: currentUser?.email || ''
      },
      theme: { color: '#1B6FC9' },
      // Show UPI first (most Indian users pay via UPI), then cards/netbanking/wallets.
      config: {
        display: {
          blocks: {
            upi: {
              name: 'Pay via UPI',
              instruments: [{ method: 'upi' }]
            },
            other: {
              name: 'Cards, Netbanking & Wallets',
              instruments: [
                { method: 'card' },
                { method: 'netbanking' },
                { method: 'wallet' }
              ]
            }
          },
          sequence: ['block.upi', 'block.other'],
          preferences: { show_default_blocks: false }
        }
      },
      handler: async function (response) {
        // 3. Payment succeeded on Razorpay's side — verify it on OUR backend
        // before treating the subscription as active.
        try {
          const verifyRes = await fetch(`${BACKEND_URL}/api/payments/verify`, {
            method: 'POST',
            headers: {
              'Content-Type': 'application/json',
              'Authorization': `Bearer ${authToken}`
            },
            body: JSON.stringify({
              razorpay_order_id: response.razorpay_order_id,
              razorpay_payment_id: response.razorpay_payment_id,
              razorpay_signature: response.razorpay_signature,
              plan
            })
          });
          if (!verifyRes.ok) {
            const err = await verifyRes.json().catch(() => ({}));
            throw new Error(err.detail || 'Payment verification failed.');
          }
          const result = await verifyRes.json();

          // Refresh local user state so subscription status is up to date
          // without needing a full page reload.
          if (currentUser) {
            currentUser.subscription_plan = result.plan;
            currentUser.subscription_active_until = result.subscription_active_until;
            localStorage.setItem('hv_user', JSON.stringify(currentUser));
            renderSubscriptionStatus(currentUser);
          }
          loadPaymentHistory();
          loadDashboard(); // refresh interviews-left, banners and the "New Interview" pre-check

          if (appliedCoupon) removeCoupon();
          showToast(`${PLAN_LABELS[plan]} activated! 🎉`, false);
        } catch (verifyErr) {
          // Money was captured by Razorpay but our verification failed —
          // this should be rare, but don't silently say "success" here.
          showToast(verifyErr.message || 'Payment received but verification failed — contact support.', true);
        } finally {
          if (btnEl) { btnEl.disabled = false; btnEl.textContent = btnEl.dataset.originalText; }
        }
      },
      modal: {
        // User closed the popup without paying — just reset the button.
        ondismiss: function () {
          if (btnEl) { btnEl.disabled = false; btnEl.textContent = btnEl.dataset.originalText; }
        }
      }
    };

    const rzp = new Razorpay(options);
    rzp.on('payment.failed', function (response) {
      showToast(response?.error?.description || 'Payment failed. Please try again.', true);
      if (btnEl) { btnEl.disabled = false; btnEl.textContent = btnEl.dataset.originalText; }
    });
    rzp.open();
  } catch (err) {
    showToast(err.message || 'Something went wrong. Please try again.', true);
    if (btnEl) { btnEl.disabled = false; btnEl.textContent = btnEl.dataset.originalText; }
  }
}

// ────────────────────────────────────────────
// PROFILE INFO (avatar trigger, mini dropdown, big panel)
// ────────────────────────────────────────────
function getInitials(name) {
  if (!name) return '?';
  const parts = name.trim().split(/\s+/);
  const initials = parts.length > 1
    ? parts[0][0] + parts[parts.length - 1][0]
    : parts[0].slice(0, 2);
  return initials.toUpperCase();
}

// Renders either the uploaded photo (if any) or initials into an avatar circle
function renderAvatarEl(elId, user) {
  const el = document.getElementById(elId);
  if (!el) return;
  if (user && user.profile_picture) {
    el.innerHTML = `<img src="${user.profile_picture}" alt="Profile photo" style="width:100%;height:100%;object-fit:cover;border-radius:50%;">`;
  } else {
    el.textContent = getInitials(user && user.name);
  }

  // Golden ring + crown badge once a subscription is active — this is
  // what makes the account visibly "premium" at a glance, everywhere
  // the avatar shows up (header, mini-dropdown, big profile panel).
  const activeUntil = user?.subscription_active_until ? new Date(user.subscription_active_until) : null;
  const isPremium = !!(activeUntil && activeUntil.getTime() > Date.now());
  el.classList.toggle('is-premium', isPremium);

  if (elId === 'headerAvatar') {
    const badge = document.getElementById('headerCrownBadge');
    if (badge) badge.classList.toggle('show', isPremium);
  }
  if (elId === 'miniAvatar') {
    const badge = document.getElementById('miniCrownBadge');
    if (badge) badge.classList.toggle('show', isPremium);
  }

  // The big avatar on the Personal Info page doubles as a click-to-zoom
  // preview, but only when there's an actual photo — clicking initials
  // shouldn't open an empty lightbox.
  if (elId === 'profileAvatar') {
    const hasPhoto = !!(user && user.profile_picture);
    const ring = document.getElementById('profileAvatarRing');
    if (ring) {
      ring.classList.toggle('has-photo', hasPhoto);
      ring.classList.toggle('is-premium', isPremium);
    }
  }
}

// ────────────────────────────────────────────
// PREMIUM DASHBOARD BANNER — shown front-and-center on the main
// dashboard (not tucked inside the account panel) whenever the
// user's subscription is currently active.
// ────────────────────────────────────────────
function renderPremiumDashboardBanner(user) {
  const banner = document.getElementById('premiumDashBanner');
  if (!banner) return;

  const activeUntil = user?.subscription_active_until ? new Date(user.subscription_active_until) : null;
  const isActive = !!(activeUntil && activeUntil.getTime() > Date.now());

  if (!isActive) {
    banner.classList.add('hidden');
    return;
  }

  const planLabel = user.subscription_plan === 'monthly' ? 'Monthly Plan' : 'Weekly Plan';
  const daysLeft = Math.max(1, Math.ceil((activeUntil.getTime() - Date.now()) / 86400000));
  const expiryText = activeUntil.toLocaleDateString('en-IN', { day: 'numeric', month: 'short', year: 'numeric' });

  document.getElementById('premiumDashTitle').textContent = `Premium Member — ${planLabel}`;
  const pq = dashStats && dashStats.plan_interviews;
  const quotaText = pq && pq.active ? `${pq.remaining} of ${pq.total} interviews left · ` : '';
  document.getElementById('premiumDashSub').textContent = `${quotaText}Valid till ${expiryText}`;
  document.getElementById('premiumDashDays').textContent = `${daysLeft} day${daysLeft === 1 ? '' : 's'} left`;
  banner.classList.remove('hidden');
}

// ────────────────────────────────────────────
// AVATAR PREVIEW LIGHTBOX
// ────────────────────────────────────────────
function openAvatarPreview() {
  if (!currentUser || !currentUser.profile_picture) return; // nothing to enlarge yet
  document.getElementById('avatarPreviewImg').src = currentUser.profile_picture;
  document.getElementById('avatarPreviewOverlay').classList.add('open');
}

function closeAvatarPreview() {
  document.getElementById('avatarPreviewOverlay').classList.remove('open');
}

document.addEventListener('keydown', (e) => {
  if (e.key === 'Escape') closeAvatarPreview();
});

function populatePersonalInfo(user) {
  if (!user) return;
  const firstName = (user.name || '').trim().split(/\s+/)[0] || '';

  renderAvatarEl('headerAvatar', user);
  renderAvatarEl('miniAvatar', user);
  renderAvatarEl('profileAvatar', user);

  document.getElementById('miniEmail').textContent = user.email || '—';
  document.getElementById('miniGreeting').textContent = `Hi, ${firstName || 'there'}!`;

  document.getElementById('profileName').textContent = user.name || '—';
  document.getElementById('profileEmail').textContent = user.email || '—';

  renderSubscriptionStatus(user);
}

// ────────────────────────────────────────────
// SUBSCRIPTION STATUS — active-plan banner, gold profile chip,
// and the "Get a membership plan" card, all driven off
// user.subscription_plan / user.subscription_active_until.
// ────────────────────────────────────────────
function renderSubscriptionStatus(user) {
  const banner   = document.getElementById('activePlanBanner');
  const chip     = document.getElementById('profileGoldChip');
  const card     = document.getElementById('profileMembershipCard');
  const cardTitle = document.getElementById('profileMembershipTitle');
  const cardSub   = document.getElementById('profileMembershipSub');
  const cardBtn   = document.getElementById('profileMembershipBtn');

  const activeUntil = user?.subscription_active_until ? new Date(user.subscription_active_until) : null;
  const isActive = !!(activeUntil && activeUntil.getTime() > Date.now());

  renderPremiumDashboardBanner(user); // front-of-dashboard banner + welcome chip

  if (!isActive) {
    banner.classList.add('hidden');
    chip.classList.remove('show');
    card.classList.remove('is-active');
    cardTitle.textContent = 'Get a membership plan';
    cardTitle.classList.remove('is-gold');
    cardSub.textContent = 'Unlock access to more premium features';
    cardBtn.textContent = 'Explore plans';
    return;
  }

  const planLabel = user.subscription_plan === 'monthly' ? 'Monthly Plan' : 'Weekly Plan';
  const daysLeft = Math.max(1, Math.ceil((activeUntil.getTime() - Date.now()) / 86400000));
  const expiryText = activeUntil.toLocaleDateString('en-IN', { day: 'numeric', month: 'short', year: 'numeric' });

  // Active-plan banner on the Payment page
  document.getElementById('activePlanName').textContent = `${planLabel} — Active`;
  const apq = dashStats && dashStats.plan_interviews;
  const apQuota = apq && apq.active ? `${apq.remaining} of ${apq.total} interviews left · ` : '';
  document.getElementById('activePlanExpiry').textContent = `${apQuota}Valid till ${expiryText}`;
  document.getElementById('activePlanDays').textContent = `${daysLeft} day${daysLeft === 1 ? '' : 's'} left`;
  banner.classList.remove('hidden');

  // Gold crown chip next to the profile name
  chip.classList.add('show');

  // Membership card turns gold and reflects the current plan
  card.classList.add('is-active');
  cardTitle.textContent = `👑 ${planLabel} — Active`;
  cardTitle.classList.add('is-gold');
  cardSub.textContent = `Valid till ${expiryText} (${daysLeft} day${daysLeft === 1 ? '' : 's'} left)`;
  cardBtn.textContent = 'Renew / View plans';
}

// ────────────────────────────────────────────
// PAYMENT HISTORY — GET /api/payments/history
// ────────────────────────────────────────────
async function loadPaymentHistory() {
  const emptyEl = document.getElementById('paymentHistoryEmpty');
  const tableEl = document.getElementById('paymentHistoryTable');
  const bodyEl  = document.getElementById('paymentHistoryBody');

  try {
    const res = await fetch(`${BACKEND_URL}/api/payments/history`, {
      headers: { 'Authorization': `Bearer ${authToken}` }
    });
    if (!res.ok) {
      // Don't fail silently — log it so it's debuggable from DevTools
      // Console/Network tab instead of just staying stuck on "No payments yet".
      const errBody = await res.text().catch(() => '');
      console.error(`[payments/history] request failed: ${res.status} ${errBody}`);
      return;
    }
    const data = await res.json();
    const transactions = data.transactions || [];

    if (transactions.length === 0) {
      emptyEl.classList.remove('hidden');
      tableEl.classList.add('hidden');
      return;
    }

    bodyEl.innerHTML = transactions.map(t => {
      const amount = t.coupon_code
        ? `${t.amount_paise === 0 ? 'Free' : inr(t.amount_paise)} <small style="opacity:.6">(${escapeHtml(t.coupon_code)}${t.discount_percent ? ' · ' + t.discount_percent + '% off' : ''})</small>`
        : inr(t.amount_paise);
      const paidOn = new Date(t.created_at).toLocaleDateString('en-IN', { day: 'numeric', month: 'short', year: 'numeric' });
      const validTill = new Date(t.active_until).toLocaleDateString('en-IN', { day: 'numeric', month: 'short', year: 'numeric' });
      return `
        <tr>
          <td>${t.plan_label}</td>
          <td class="hv-amount">${amount}</td>
          <td>${t.interviews_granted != null ? t.interviews_granted : '—'}</td>
          <td>${paidOn}</td>
          <td>${validTill}</td>
          <td><span class="history-status-pill">${t.status}</span></td>
        </tr>`;
    }).join('');

    emptyEl.classList.add('hidden');
    tableEl.classList.remove('hidden');
  } catch (err) {
    console.error('[payments/history] error:', err);
  }
}

// Show whatever we already have in localStorage immediately,
// then refresh once /api/dashboard responds below.
if (currentUser) populatePersonalInfo(currentUser);
loadPaymentHistory();

// ────────────────────────────────────────────
// Shared helper: PUT /api/auth/profile (name and/or photo)
// ────────────────────────────────────────────
async function saveProfile(payload) {
  const res = await fetch(`${BACKEND_URL}/api/auth/profile`, {
    method: 'PUT',
    headers: {
      'Content-Type': 'application/json',
      'Authorization': `Bearer ${authToken}`
    },
    body: JSON.stringify(payload)
  });
  const data = await res.json().catch(() => ({}));
  if (!res.ok) throw new Error(data.detail || 'Something went wrong. Please try again.');

  currentUser = data;
  localStorage.setItem('hv_user', JSON.stringify(currentUser));
  populatePersonalInfo(currentUser);
  return currentUser;
}

// ────────────────────────────────────────────
// AVATAR UPLOAD
// ────────────────────────────────────────────
function triggerAvatarUpload() {
  document.getElementById('avatarFileInput').click();
}

function resizeImageFile(file, maxDim, quality) {
  return new Promise((resolve, reject) => {
    const reader = new FileReader();
    reader.onerror = () => reject(new Error('Could not read that file.'));
    reader.onload = () => {
      const img = new Image();
      img.onerror = () => reject(new Error('That doesn\'t look like a valid image.'));
      img.onload = () => {
        let { width, height } = img;
        if (width > height) {
          if (width > maxDim) { height = Math.round(height * maxDim / width); width = maxDim; }
        } else {
          if (height > maxDim) { width = Math.round(width * maxDim / height); height = maxDim; }
        }
        const canvas = document.createElement('canvas');
        canvas.width = width;
        canvas.height = height;
        canvas.getContext('2d').drawImage(img, 0, 0, width, height);
        resolve(canvas.toDataURL('image/jpeg', quality));
      };
      img.src = reader.result;
    };
    reader.readAsDataURL(file);
  });
}

async function handleAvatarFile(e) {
  const file = e.target.files[0];
  e.target.value = ''; // allow re-selecting the same file later
  if (!file) return;

  if (!file.type.startsWith('image/')) {
    showToast('Please choose an image file.', true);
    return;
  }

  try {
    const dataUrl = await resizeImageFile(file, 400, 0.82);
    await saveProfile({ profile_picture: dataUrl });
    showToast('Profile photo updated!');
  } catch (err) {
    showToast(err.message || 'Could not update photo.', true);
  }
}

async function removeAvatarPhoto() {
  if (!currentUser || !currentUser.profile_picture) return; // nothing to remove
  if (!confirm('Remove your profile photo?')) return;

  try {
    // Empty string tells the backend to explicitly clear profile_picture
    // (as opposed to omitting the field, which leaves it untouched).
    await saveProfile({ profile_picture: '' });
    closeAvatarPreview();
    showToast('Profile photo removed.');
  } catch (err) {
    showToast(err.message || 'Could not remove photo.', true);
  }
}

// ────────────────────────────────────────────
// EDIT NAME
// ────────────────────────────────────────────
function startEditName() {
  document.getElementById('nameInput').value = currentUser?.name || '';
  document.getElementById('nameDisplay').classList.add('hidden');
  document.getElementById('nameEditForm').classList.remove('hidden');
  document.getElementById('nameInput').focus();
}

function cancelNameEdit() {
  document.getElementById('nameEditForm').classList.add('hidden');
  document.getElementById('nameDisplay').classList.remove('hidden');
}

async function saveNameEdit() {
  const val = document.getElementById('nameInput').value.trim();
  if (!val) { showToast('Name cannot be empty.', true); return; }

  const btn = document.getElementById('nameSaveBtn');
  btn.disabled = true;
  btn.textContent = 'Saving...';
  try {
    await saveProfile({ name: val });
    cancelNameEdit();
    showToast('Name updated!');
  } catch (err) {
    showToast(err.message, true);
  } finally {
    btn.disabled = false;
    btn.textContent = 'Save';
  }
}

// ────────────────────────────────────────────
// CHANGE PASSWORD
// ────────────────────────────────────────────
// Mirrors models/auth_utils.py's validate_password_strength on the
// backend — checked client-side too so the person gets an immediate,
// specific message instead of typing a 6-char password that passes
// here and then gets rejected by the server with no warning.
function getPasswordStrengthError(password) {
  if (!password || password.length < 8) {
    return 'Password must be at least 8 characters long and include an uppercase letter, a lowercase letter, a number, and a special character.';
  }
  if (!/[A-Z]/.test(password)) {
    return 'Password must include at least one uppercase letter.';
  }
  if (!/[a-z]/.test(password)) {
    return 'Password must include at least one lowercase letter.';
  }
  if (!/\d/.test(password)) {
    return 'Password must include at least one number.';
  }
  if (!/[!@#$%^&*()_+\-=\[\]{};':"\\|,.<>\/?`~]/.test(password)) {
    return 'Password must include at least one special character.';
  }
  return null;
}

async function handleChangePassword() {
  const currentPassword = document.getElementById('currentPasswordInput').value;
  const newPassword = document.getElementById('newPasswordInput').value;
  const confirmPassword = document.getElementById('confirmPasswordInput').value;

  if (!currentPassword || !newPassword || !confirmPassword) {
    showToast('Please fill in all three fields.', true);
    return;
  }
  if (newPassword !== confirmPassword) {
    showToast('New passwords do not match.', true);
    return;
  }
  const passwordError = getPasswordStrengthError(newPassword);
  if (passwordError) {
    showToast(passwordError, true);
    return;
  }

  const btn = document.getElementById('updatePasswordBtn');
  btn.disabled = true;
  btn.textContent = 'Updating...';

  try {
    const res = await fetch(`${BACKEND_URL}/api/auth/change-password`, {
      method: 'POST',
      headers: {
        'Content-Type': 'application/json',
        'Authorization': `Bearer ${authToken}`
      },
      body: JSON.stringify({ current_password: currentPassword, new_password: newPassword })
    });
    const data = await res.json().catch(() => ({}));

    if (!res.ok) {
      throw new Error(data.detail || 'Could not update password.');
    }

    document.getElementById('currentPasswordInput').value = '';
    document.getElementById('newPasswordInput').value = '';
    document.getElementById('confirmPasswordInput').value = '';
    showToast('Password updated!');

  } catch (err) {
    showToast(err.message || 'Could not update password.', true);
  } finally {
    btn.disabled = false;
    btn.textContent = 'Update Password';
  }
}
// ────────────────────────────────────────────
let pendingNewEmail = null;
let resendCooldownTimer = null;

function startEditEmail() {
  document.getElementById('newEmailInput').value = '';
  document.getElementById('emailDisplay').classList.add('hidden');
  document.getElementById('emailEditForm').classList.remove('hidden');
  document.getElementById('emailOtpForm').classList.add('hidden');
  document.getElementById('newEmailInput').focus();
}

function cancelEmailEdit() {
  document.getElementById('emailEditForm').classList.add('hidden');
  document.getElementById('emailOtpForm').classList.add('hidden');
  document.getElementById('emailDisplay').classList.remove('hidden');
  pendingNewEmail = null;
  clearInterval(resendCooldownTimer);
}

async function sendEmailOtp(isResend) {
  const emailToUse = isResend ? pendingNewEmail : document.getElementById('newEmailInput').value.trim();
  if (!emailToUse) { showToast('Enter a new email address.', true); return; }

  const btn = isResend ? document.getElementById('resendOtpBtn') : document.getElementById('emailSendBtn');
  const originalText = btn.textContent;
  btn.disabled = true;
  if (!isResend) btn.textContent = 'Sending...';

  try {
    const res = await fetch(`${BACKEND_URL}/api/auth/change-email/request`, {
      method: 'POST',
      headers: { 'Content-Type': 'application/json', 'Authorization': `Bearer ${authToken}` },
      body: JSON.stringify({ new_email: emailToUse })
    });
    const data = await res.json().catch(() => ({}));
    if (!res.ok) throw new Error(data.detail || 'Could not send the code. Please try again.');

    pendingNewEmail = emailToUse;
    document.getElementById('otpSentNote').textContent = `Code sent to ${emailToUse}`;
    document.getElementById('emailEditForm').classList.add('hidden');
    document.getElementById('emailOtpForm').classList.remove('hidden');
    document.getElementById('emailOtpInput').value = '';
    document.getElementById('emailOtpInput').focus();
    startResendCooldown();
    showToast(isResend ? 'Code resent!' : 'Verification code sent!');
  } catch (err) {
    showToast(err.message, true);
    if (!isResend) { btn.disabled = false; btn.textContent = originalText; }
  }
}

function startResendCooldown() {
  const btn = document.getElementById('resendOtpBtn');
  let seconds = 45; // matches backend OTP_RESEND_COOLDOWN_SECONDS
  btn.disabled = true;
  btn.textContent = `Resend code (${seconds}s)`;
  clearInterval(resendCooldownTimer);
  resendCooldownTimer = setInterval(() => {
    seconds--;
    if (seconds <= 0) {
      clearInterval(resendCooldownTimer);
      btn.disabled = false;
      btn.textContent = 'Resend code';
    } else {
      btn.textContent = `Resend code (${seconds}s)`;
    }
  }, 1000);
}

async function verifyEmailOtp() {
  const otp = document.getElementById('emailOtpInput').value.trim();
  if (!otp) { showToast('Enter the 6-digit code.', true); return; }
  if (!pendingNewEmail) { showToast('Please request a new code.', true); return; }

  const btn = document.getElementById('emailVerifyBtn');
  btn.disabled = true;
  btn.textContent = 'Verifying...';

  try {
    const res = await fetch(`${BACKEND_URL}/api/auth/change-email/verify`, {
      method: 'POST',
      headers: { 'Content-Type': 'application/json', 'Authorization': `Bearer ${authToken}` },
      body: JSON.stringify({ new_email: pendingNewEmail, otp })
    });
    const data = await res.json().catch(() => ({}));
    if (!res.ok) throw new Error(data.detail || 'Verification failed. Please try again.');

    // Backend returns a fresh Token { access_token, user } since the email claim changed
    authToken = data.access_token;
    currentUser = data.user;
    localStorage.setItem('hv_token', authToken);
    localStorage.setItem('hv_user', JSON.stringify(currentUser));
    populatePersonalInfo(currentUser);
    cancelEmailEdit();
    clearInterval(resendCooldownTimer);
    showToast('Email updated successfully!');
  } catch (err) {
    showToast(err.message, true);
  } finally {
    btn.disabled = false;
    btn.textContent = 'Verify & Update';
  }
}

function formatDate(isoString) {
  if (!isoString) return '—';
  const d = new Date(isoString);
  return d.toLocaleDateString('en-IN', { day: 'numeric', month: 'short', year: 'numeric' });
}

function getScoreColor(score) {
  if (score == null) return 'var(--hv-text-faint)';
  if (score >= 8) return 'var(--hv-text-green)';
  if (score >= 6) return 'var(--hv-text-amber)';
  return 'var(--hv-text-red)';
}

// Free-trial banner: only while the NEXT interview would come from the
// free trial (i.e. no organization plan / individual plan is covering it).
function renderFreeTrialBanner(stats) {
  const banner = document.getElementById('freeTrialBanner');
  const text = document.getElementById('freeTrialText');
  const badges = document.getElementById('freeTrialBadges');

  const freeTotal = stats.free_interviews_total || 2;
  const remaining = stats.interviews_remaining_free;
  const usedFree = Math.max(0, freeTotal - remaining);
  const showFree = stats.access && stats.access.source === 'free' && remaining > 0;

  if (showFree) {
    banner.style.display = 'flex';
    text.textContent = `You have ${remaining} free interview${remaining > 1 ? 's' : ''} remaining`;
    let html = '';
    for (let i = 0; i < freeTotal; i++) {
      html += i < usedFree
        ? `<div class="trial-dot used">✓</div>`
        : `<div class="trial-dot available">${i + 1}</div>`;
    }
    badges.innerHTML = html;
  } else {
    banner.style.display = 'none';
  }
}

// Organization banner: shown only to students the admin added to an
// organization. Individual users never see it.
function renderOrgBanner(user, stats) {
  const banner = document.getElementById('orgDashBanner');
  if (!banner) return;
  const org = user && user.organization;
  const oq = stats && stats.organization_interviews;
  if (!org || !oq) { banner.classList.add('hidden'); return; }

  document.getElementById('orgDashTitle').textContent = `${org.name} — Organization plan`;
  const daysEl = document.getElementById('orgDashDays');
  const subEl = document.getElementById('orgDashSub');

  if (oq.is_active) {
    const until = org.active_until ? new Date(org.active_until) : null;
    const daysLeft = until ? Math.max(1, Math.ceil((until.getTime() - Date.now()) / 86400000)) : null;
    const untilText = until ? until.toLocaleDateString('en-IN', { day: 'numeric', month: 'short', year: 'numeric' }) : '';
    subEl.textContent = `${oq.remaining} of ${oq.total} interviews left` + (untilText ? ` · Valid till ${untilText}` : '');
    daysEl.textContent = daysLeft ? `${daysLeft} day${daysLeft === 1 ? '' : 's'} left` : 'Active';
  } else {
    subEl.textContent = 'This organization plan has expired — please contact your organization admin.';
    daysEl.textContent = 'Expired';
  }
  banner.classList.remove('hidden');
}

function renderStats(stats) {
  document.getElementById('statsGrid').innerHTML = `
    <div class="stat-card">
      <div class="stat-icon">🎯</div>
      <div class="stat-value stat-purple">${stats.total_interviews}</div>
      <div class="stat-label">Total Interviews</div>
    </div>
    <div class="stat-card">
      <div class="stat-icon">🎟️</div>
      <div class="stat-value stat-purple">${stats.access ? stats.access.remaining : 0}</div>
      <div class="stat-label">Interviews Left</div>
    </div>
    <div class="stat-card">
      <div class="stat-icon">✅</div>
      <div class="stat-value stat-green">${stats.completed_interviews}</div>
      <div class="stat-label">Completed</div>
    </div>
    <div class="stat-card">
      <div class="stat-icon">⭐</div>
      <div class="stat-value stat-yellow">${stats.average_score || '—'}</div>
      <div class="stat-label">Average Score</div>
    </div>
    <div class="stat-card">
      <div class="stat-icon">🏆</div>
      <div class="stat-value stat-pink">${stats.best_score || '—'}</div>
      <div class="stat-label">Best Score</div>
    </div>`;
}

function getSectorBadge(i) {
  if (i.sector === 'government') {
    const label = i.government_domain ? `🏛️ ${escapeHtml(i.government_domain)}` : '🏛️ Government';
    return `<span class="sector-badge sector-government">${label}</span>`;
  }
  return `<span class="sector-badge sector-private">💼 Private</span>`;
}

function getRoundBadge(i) {
  if (i.sector !== 'private' || !i.interview_round || i.interview_round === 'mixed') return '';
  const map = {
    technical: { icon: '🖥️', label: 'Technical Round' },
    hr: { icon: '🗣️', label: 'HR Round' }
  };
  const r = map[i.interview_round];
  if (!r) return '';
  return `<span class="sector-badge" style="background:rgba(242,138,75,0.15);color:var(--hv-text-orange);border:1px solid rgba(242,138,75,0.3)">${r.icon} ${r.label}</span>`;
}

function renderInterviews(interviews) {
  const list = document.getElementById('interviewsList');
  if (!interviews || interviews.length === 0) {
    list.innerHTML = `
      <div class="empty-state">
        <div class="empty-state-icon">📋</div>
        <div style="font-weight:700;font-size:1.1rem;margin-bottom:0.5rem">No interviews yet</div>
        <div style="font-size:0.9rem">Start your first interview to see your progress here</div>
      </div>`;
    return;
  }

  list.innerHTML = interviews.map(i => `
    <div class="interview-card" onclick="window.location.href='/history?id=${i.id}'">
      <div>
        <div class="interview-role">${escapeHtml(i.role)}</div>
        <div class="interview-date">📅 ${formatDate(i.started_at)}</div>
      </div>
      <div class="interview-meta">
        ${getSectorBadge(i)}
        ${getRoundBadge(i)}
        <div class="interview-score" style="color:${getScoreColor(i.overall_score)}">
          ${i.overall_score != null ? `${i.overall_score}/10` : '—'}
        </div>
        <span class="status-badge status-${i.status}" ${i.status === 'failed' && i.failure_reason ? `title="${escapeHtml(i.failure_reason)}"` : ''}>
         ${i.status === 'completed' ? '✅ Completed'
            : i.status === 'cheating_terminated' ? '🚨 Terminated'
            : i.status === 'failed' ? '⚠️ Failed'
            : '🔄 In Progress'}
        </span>
      </div>
    </div>`).join('');
}

// ────────────────────────────────────────────
// Aptitude + coding results (from /api/dashboard "aptitude" / "coding")
// ────────────────────────────────────────────
function pctColor(pct) {
  if (pct == null) return 'var(--hv-text-muted)';
  if (pct >= 70) return '#4C7A5E';
  if (pct >= 40) return '#eab308';
  return '#f87171';
}

function prettyLabel(text, fallback) {
  if (!text) return fallback;
  const t = String(text).replace(/[_-]+/g, ' ').trim();
  return t.charAt(0).toUpperCase() + t.slice(1);
}

function formatDuration(sec) {
  if (sec == null) return '';
  const m = Math.floor(sec / 60), s = sec % 60;
  return m > 0 ? `${m}m ${s}s` : `${s}s`;
}

function miniStat(icon, value, label, cls) {
  return `<div class="stat-card"><div class="stat-icon">${icon}</div><div class="stat-value ${cls}">${value}</div><div class="stat-label">${label}</div></div>`;
}

// kind: 'aptitude' | 'coding'
function renderRoundSection(kind, block) {
  const isApt = kind === 'aptitude';
  const statsEl = document.getElementById(isApt ? 'aptitudeStats' : 'codingStats');
  const listEl = document.getElementById(isApt ? 'aptitudeList' : 'codingList');
  const sectionEl = document.getElementById(isApt ? 'aptitudeSection' : 'codingSection');
  if (!statsEl || !listEl) return;
  if (!block) { sectionEl.style.display = 'none'; return; }   // older backend: nothing to show

  const pct = (v) => (v == null ? '—' : `${v}%`);
  statsEl.innerHTML = isApt
    ? miniStat('📝', block.completed, 'Tests Completed', 'stat-purple')
      + miniStat('⭐', pct(block.average_score), 'Average Score', 'stat-yellow')
      + miniStat('🏆', pct(block.best_score), 'Best Score', 'stat-pink')
    : miniStat('📝', block.completed, 'Rounds Completed', 'stat-purple')
      + miniStat('✅', block.problems_solved || 0, 'Problems Solved', 'stat-green')
      + miniStat('⭐', pct(block.average_score), 'Average Score', 'stat-yellow')
      + miniStat('🏆', pct(block.best_score), 'Best Score', 'stat-pink');

  if (!block.recent || block.recent.length === 0) {
    listEl.innerHTML = `
      <div class="round-empty">
        <div style="font-weight:700;margin-bottom:0.4rem">${isApt ? 'No aptitude tests yet' : 'No coding rounds yet'}</div>
        <a class="section-link" href="${isApt ? '/aptitude' : '/coding'}">${isApt ? 'Take an aptitude test →' : 'Start a coding round →'}</a>
      </div>`;
    return;
  }

  const target = isApt ? '/history?tab=aptitude' : '/history?tab=coding';
  listEl.innerHTML = block.recent.map(r => {
    const terminated = r.status === 'cheating_terminated';
    const detail = isApt
      ? `${r.correct_count ?? 0}/${r.total_questions} correct`
      : `${r.solved_count ?? 0}/${r.total_questions} solved`;
    const score = terminated || r.score_percent == null ? '—' : `${detail} · ${r.score_percent}%`;
    const meta = [formatDate(r.completed_at), formatDuration(r.time_taken_seconds)].filter(Boolean).join(' · ');
    return `
    <div class="interview-card" onclick="window.location.href='${target}'">
      <div>
        <div class="interview-role">${isApt ? '🧮' : '💻'} ${escapeHtml(prettyLabel(r.topic, 'Mixed topics'))}</div>
        <div class="interview-date">📅 ${meta}</div>
      </div>
      <div class="interview-meta">
        <span class="sector-badge sector-private">${escapeHtml(prettyLabel(r.difficulty, 'Mixed'))}</span>
        <div class="interview-score" style="color:${terminated ? '#f87171' : pctColor(r.score_percent)}">${score}</div>
        <span class="status-badge status-${r.status}">${terminated ? '🚨 Terminated' : '✅ Completed'}</span>
      </div>
    </div>`;
  }).join('');
}

async function loadDashboard() {
  try {
    const res = await fetch(`${BACKEND_URL}/api/dashboard`, {
      headers: { 'Authorization': `Bearer ${authToken}` }
    });

    if (!res.ok) {
      if (res.status === 401) {
        // Stale/invalid token — clear it before redirecting, otherwise
        // /auth sees a token still sitting in localStorage and
        // bounces straight back to /dashboard, which hits 401 again,
        // causing an infinite /auth <-> /dashboard redirect loop.
        localStorage.removeItem('hv_token');
        localStorage.removeItem('hv_user');
        window.location.href = '/auth';
        return;
      }
      throw new Error('Failed to load dashboard');
    }

    const data = await res.json();

    // Welcome text
    document.getElementById('welcomeText').textContent =
      `Welcome back, ${data.user.name.split(' ')[0]}! 👋`;

    // Keep the quota numbers BEFORE rendering profile widgets — the plan
    // banners read "X of Y interviews left" from dashStats.
    dashStats = data.stats;
    dashAccess = data.stats.access;
    if (currentUser) {
      currentUser.organization = data.user.organization || null;
      currentUser.account_type = data.user.account_type || 'individual';
    }

    // Profile widgets (header avatar, mini dropdown, big panel)
    populatePersonalInfo(data.user);

    // Free trial banner (only while the free trial is what's being used)
    renderFreeTrialBanner(data.stats);
    renderOrgBanner(data.user, data.stats);

    // Stats
    renderStats(data.stats);

    // Recent interviews
    renderInterviews(data.recent_interviews);

    // Aptitude tests and coding rounds
    renderRoundSection('aptitude', data.aptitude);
    renderRoundSection('coding', data.coding);

  } catch (err) {
    console.error('Dashboard error:', err);
    document.getElementById('statsGrid').innerHTML =
      '<div style="color:#f87171;padding:1rem">Could not load dashboard. Is the backend running?</div>';
  }
}

loadDashboard();