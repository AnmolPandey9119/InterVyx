// ════════════════════════════════════════════════
// Intervyx AI — Auth Logic
// Password login/signup with inline email OTP verification,
// and OTP-based forgot password.
// ════════════════════════════════════════════════

let signupEmailVerified = false;   // true once the OTP for the current signup email is confirmed
let signupOtpSentForEmail = null;  // which email the last "Send OTP" was sent to

// ────────────────────────────────────────────────
// ACCOUNT TYPE — 'individual' (default) or 'organization' (college students)
// Shared by the login and signup pages; remembered across visits.
// ────────────────────────────────────────────────
let accountType = 'individual';

function setAccountType(type, { persist = true } = {}) {
  if (type !== 'individual' && type !== 'organization') type = 'individual';
  const changed = type !== accountType;
  accountType = type;
  if (persist) { try { localStorage.setItem('hv_account_type', type); } catch (e) {} }

  document.body.classList.toggle('acct-org', type === 'organization');
  document.querySelectorAll('.acct-tab').forEach(t =>
    t.classList.toggle('active', t.dataset.acct === type));

  const isOrg = type === 'organization';
  const emailPh = isOrg ? 'you@gmail.com (your own email)' : 'you@email.com';
  ['loginEmail', 'signupEmail'].forEach(id => {
    const el = document.getElementById(id);
    if (el) el.placeholder = emailPh;
  });
  const reqMark = '<span class="required-mark">*</span>';
  const sl = document.getElementById('signupEmailLabel');
  if (sl) sl.innerHTML = (isOrg ? 'Your email' : 'Email') + reqMark;
  const ll = document.getElementById('loginEmailLabel');
  if (ll) ll.innerHTML = (isOrg ? 'Your email' : 'Email') + reqMark;
  const ls = document.getElementById('loginSubtitle');
  if (ls) ls.textContent = isOrg
    ? 'Log in with your email and password'
    : 'Log in to continue your interview practice';
  const ss = document.getElementById('signupSubtitle');
  if (ss) ss.textContent = isOrg
    ? 'Verify your organization details, then set your password'
    : 'Start practicing for your dream job today';

  // A verified email only counts for the tab it was verified under.
  if (changed) resetSignupVerification();
}

function resetSignupVerification() {
  signupEmailVerified = false;
  signupOtpSentForEmail = null;
  const email = document.getElementById('signupEmail');
  if (!email) return;
  email.readOnly = false;
  const badge = document.getElementById('emailVerifiedBadge');
  const btn = document.getElementById('sendOtpBtn');
  const block = document.getElementById('signupOtpBlock');
  if (badge) badge.style.display = 'none';
  if (btn) { btn.style.display = 'inline-block'; btn.disabled = false; btn.textContent = 'Send OTP'; }
  if (block) block.style.display = 'none';
}

function showPage(pageId) {
  document.querySelectorAll('.page').forEach(p => p.classList.remove('active'));
  document.getElementById(pageId).classList.add('active');
}

// Toggles a password <input> between type="password" and type="text",
// and swaps the eye / eye-off icon inside the clicked toggle button.
function togglePasswordVisibility(inputId, toggleEl) {
  const input = document.getElementById(inputId);
  const isHidden = input.type === 'password';
  input.type = isHidden ? 'text' : 'password';
  toggleEl.classList.toggle('showing', isHidden);
}

function showAuthError(elementId, message, isSuccess = false) {
  const el = document.getElementById(elementId);
  el.textContent = message;
  if (isSuccess) {
    el.style.color = '#22c55e';
    el.style.background = 'rgba(34,197,94,0.1)';
    el.style.border = '1px solid rgba(34,197,94,0.3)';
  } else {
    el.style.color = '';
    el.style.background = '';
    el.style.border = '';
  }
  el.classList.add('show');
  setTimeout(() => el.classList.remove('show'), message.length > 90 ? 12000 : 5000);
}

async function postJSON(path, body) {
  const res = await fetch(`${BACKEND_URL}${path}`, {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify(body)
  });
  const data = await res.json().catch(() => ({}));
  return { ok: res.ok, status: res.status, data };
}

// ────────────────────────────────────────────────
// PASSWORD STRENGTH CHECK
// Min 8 chars, at least 1 uppercase, 1 lowercase, 1 number, 1 special char.
// Mirrors the backend rule in intervyx-backend/models/auth_utils.py
// ────────────────────────────────────────────────
const PASSWORD_REQUIREMENTS_MESSAGE =
  'Password must be at least 8 characters and include an uppercase letter, ' +
  'a lowercase letter, a number, and a special character.';

function isStrongPassword(password) {
  if (!password || password.length < 8) return false;
  if (!/[A-Z]/.test(password)) return false;
  if (!/[a-z]/.test(password)) return false;
  if (!/\d/.test(password)) return false;
  if (!/[!@#$%^&*()_+\-=\[\]{};':"\\|,.<>\/?`~]/.test(password)) return false;
  return true;
}

function saveSession(token, user) {
  authToken = token;
  currentUser = user;
  localStorage.setItem('hv_token', authToken);
  localStorage.setItem('hv_user', JSON.stringify(currentUser));
}

// ────────────────────────────────────────────────
// PASSWORD LOGIN
// ────────────────────────────────────────────────
async function handleLogin() {
  const email = document.getElementById('loginEmail').value.trim();
  const password = document.getElementById('loginPassword').value;

  if (!email || !password) {
    showAuthError('loginError', 'Please enter your email and password.');
    return;
  }

  try {
    const { ok, data } = await postJSON('/api/auth/login', { email, password, account_type: accountType });

    if (!ok) {
      showAuthError('loginError', data.detail || 'Incorrect email or password.');
      return;
    }

    saveSession(data.access_token, data.user);
    updateLoggedInUser();
    window.location.href = '/dashboard';
    
  } catch (err) {
    showAuthError('loginError', 'Could not reach server. Is the backend running?');
  }
}

// ────────────────────────────────────────────────
// SIGNUP — EMAIL VERIFICATION (inline, before account creation)
// ────────────────────────────────────────────────

// If the user edits the email after verifying it, the verification no
// longer applies to whatever's currently typed — reset the tick/state.
function onSignupEmailChanged() {
  const current = document.getElementById('signupEmail').value.trim();
  if (current !== signupOtpSentForEmail) {
    signupEmailVerified = false;
    document.getElementById('emailVerifiedBadge').style.display = 'none';
    document.getElementById('sendOtpBtn').style.display = 'inline-block';
    document.getElementById('sendOtpBtn').disabled = false;
    document.getElementById('sendOtpBtn').textContent = 'Send OTP';
    document.getElementById('signupOtpBlock').style.display = 'none';
  }
}

// Organization fields (only meaningful on the College / Organization tab)
function getOrgFields() {
  if (accountType !== 'organization') return {};
  return {
    org_name: document.getElementById('signupOrgName').value.trim(),
    org_email: document.getElementById('signupOrgEmail').value.trim(),
  };
}

async function handleSendEmailOtp(isResend = false) {
  const email = document.getElementById('signupEmail').value.trim();
  const orgFields = getOrgFields();

  if (accountType === 'organization' && (!orgFields.org_name || !orgFields.org_email)) {
    showAuthError('signupOtpMsg', 'Please enter your organization name and organization email first.');
    return;
  }
  if (!email) {
    showAuthError('signupOtpMsg', accountType === 'organization' ? 'Please enter your email first.' : 'Please enter your email first.');
    return;
  }

  const btn = document.getElementById('sendOtpBtn');
  btn.disabled = true;
  btn.textContent = 'Sending...';

  try {
    const { ok, data } = await postJSON('/api/auth/send-email-otp', { email, account_type: accountType, ...orgFields });

    if (!ok) {
      showAuthError('signupOtpMsg', data.detail || 'Could not send OTP.');
      btn.disabled = false;
      btn.textContent = 'Send OTP';
      return;
    }

    signupOtpSentForEmail = email;
    document.getElementById('signupOtpBlock').style.display = 'block';
    document.getElementById('signupOtpCode').value = '';
    btn.textContent = isResend ? 'Send OTP' : 'Sent';
    btn.disabled = false;
    showAuthError('signupOtpMsg', data.message || 'Code sent — check your email.', true);

  } catch (err) {
    showAuthError('signupOtpMsg', 'Could not reach server. Is the backend running?');
    btn.disabled = false;
    btn.textContent = 'Send OTP';
  }
}

async function handleVerifyEmailOtp() {
  const email = document.getElementById('signupEmail').value.trim();
  const otp = document.getElementById('signupOtpCode').value.trim();

  if (!otp || otp.length !== 6) {
    showAuthError('signupOtpMsg', 'Please enter the 6-character code.');
    return;
  }

  try {
    const { ok, data } = await postJSON('/api/auth/verify-email-otp', { email, otp, account_type: accountType, ...getOrgFields() });

    if (!ok) {
      showAuthError('signupOtpMsg', data.detail || 'Invalid code.');
      return;
    }

    // Verified — collapse the OTP UI, show a tick next to the email field
    signupEmailVerified = true;
    document.getElementById('signupOtpBlock').style.display = 'none';
    document.getElementById('sendOtpBtn').style.display = 'none';
    document.getElementById('emailVerifiedBadge').style.display = 'inline';
    document.getElementById('signupEmail').readOnly = true; // lock the verified email in place
    showAuthError('signupOtpMsg', 'Email verified!', true);

  } catch (err) {
    showAuthError('signupOtpMsg', 'Could not reach server. Is the backend running?');
  }
}

// ────────────────────────────────────────────────
// SIGNUP — CREATE ACCOUNT (only allowed after email is verified)
// ────────────────────────────────────────────────
async function handleSignup() {
  const name = document.getElementById('signupName').value.trim();
  const email = document.getElementById('signupEmail').value.trim();
  const password = document.getElementById('signupPassword').value;
  const confirm = document.getElementById('signupConfirm').value;

  const orgFields = getOrgFields();
  if (!name || !email || !password || !confirm ||
      (accountType === 'organization' && (!orgFields.org_name || !orgFields.org_email))) {
    showAuthError('signupError', 'Please fill in all fields.');
    return;
  }
  if (!signupEmailVerified || email !== signupOtpSentForEmail) {
    showAuthError('signupError', 'Please verify your email with the OTP first.');
    return;
  }
  if (password !== confirm) {
    showAuthError('signupError', 'Passwords do not match.');
    return;
  }
  if (!isStrongPassword(password)) {
    showAuthError('signupError', PASSWORD_REQUIREMENTS_MESSAGE);
    return;
  }

  try {
    const { ok, data } = await postJSON('/api/auth/register', { name, email, password, account_type: accountType, ...orgFields });

    if (!ok) {
      showAuthError('signupError', data.detail || 'Could not create account.');
      return;
    }

    saveSession(data.access_token, data.user);
    updateLoggedInUser();
    window.location.href = '/dashboard';

  } catch (err) {
    showAuthError('signupError', 'Could not reach server. Is the backend running?');
  }
}

// ────────────────────────────────────────────────
// FORGOT PASSWORD (OTP-based)
// ────────────────────────────────────────────────
let pendingResetEmail = null;

async function handleForgotPasswordRequest(isResend = false) {
  const email = isResend ? pendingResetEmail : document.getElementById('forgotEmail').value.trim();

  if (!email) {
    showAuthError('forgotMsg', 'Please enter your email.');
    return;
  }

  try {
    const { ok, data } = await postJSON('/api/auth/forgot-password/request', { email });

    if (!ok) {
      showAuthError('forgotMsg', data.detail || 'Something went wrong.');
      return;
    }

    pendingResetEmail = email;
    document.getElementById('forgotStep1').style.display = 'none';
    document.getElementById('forgotStep2').style.display = 'block';
    showAuthError('forgotResetMsg', data.message || 'If that email is registered, a code has been sent.', true);

  } catch (err) {
    showAuthError('forgotMsg', 'Could not reach server. Is the backend running?');
  }
}

async function handleForgotPasswordReset() {
  const otp = document.getElementById('forgotOtp').value.trim();
  const newPassword = document.getElementById('forgotNewPassword').value;

  if (!pendingResetEmail) {
    showAuthError('forgotResetMsg', 'Please request a code first.');
    return;
  }
  if (!otp || otp.length !== 6) {
    showAuthError('forgotResetMsg', 'Please enter the 6-character code.');
    return;
  }
  if (!isStrongPassword(newPassword)) {
    showAuthError('forgotResetMsg', PASSWORD_REQUIREMENTS_MESSAGE);
    return;
  }

  try {
    const { ok, data } = await postJSON('/api/auth/forgot-password/reset', {
      email: pendingResetEmail,
      otp,
      new_password: newPassword
    });

    if (!ok) {
      showAuthError('forgotResetMsg', data.detail || 'Could not reset password.');
      return;
    }

    showAuthError('forgotResetMsg', data.message || 'Password updated. Please log in.', true);
    setTimeout(() => {
      resetForgotPasswordPage();
      showPage('loginPage');
    }, 1500);

  } catch (err) {
    showAuthError('forgotResetMsg', 'Could not reach server. Is the backend running?');
  }
}

function resetForgotPasswordPage() {
  pendingResetEmail = null;
  document.getElementById('forgotStep1').style.display = 'block';
  document.getElementById('forgotStep2').style.display = 'none';
  document.getElementById('forgotEmail').value = '';
  document.getElementById('forgotOtp').value = '';
  document.getElementById('forgotNewPassword').value = '';
}

// ────────────────────────────────────────────────
// LOGOUT / SESSION HELPERS
// ────────────────────────────────────────────────
function handleLogout() {
  authToken = null;
  currentUser = null;
  localStorage.removeItem('hv_token');
  localStorage.removeItem('hv_user');
  showPage('loginPage');
}

function updateLoggedInUser() {
  const el = document.getElementById('loggedInAs');
  if (el && currentUser) el.textContent = `👤 ${currentUser.name}`;
}

window.addEventListener('DOMContentLoaded', () => {
  if (document.getElementById('loginPage')) {
    // Restore the last-used account type (or ?type=organization in the URL)
    let savedType = 'individual';
    try {
      const qp = new URLSearchParams(window.location.search).get('type');
      savedType = qp || localStorage.getItem('hv_account_type') || 'individual';
    } catch (e) {}
    setAccountType(savedType, { persist: false });

    if (authToken && currentUser) {
      window.location.href = '/dashboard';
    } else {
      const preferred = localStorage.getItem('hv_preferred_view');
      localStorage.removeItem('hv_preferred_view');
      if (preferred === 'signupPage' && document.getElementById('signupPage')) {
        showPage('signupPage');
      } else {
        showPage('loginPage');
      }
    }
  }
});