/* Intervyx — Recent Jobs.
   Shows the listings collected by the Intervyx-jobs updater (jobs.json). */
   (function () {
    'use strict';
    if (!authToken) { window.location.href = '/auth'; return; }
  
    // Change this one line if the jobs repository is renamed or moved.
    const JOBS_URL = 'https://raw.githubusercontent.com/AnmolPandey9119/Intervyx-jobs/main/jobs.json';
  
    const SITES={"Razorpay":"razorpay.com","InMobi":"inmobi.com","Rubrik":"rubrik.com","Okta":"okta.com","Zscaler":"zscaler.com","Meesho":"meesho.com","CRED":"cred.club","Paytm":"paytm.com","Atlan":"atlan.com","Netskope":"netskope.com","HighRadius":"highradius.com","Twilio":"twilio.com","Pure Storage":"purestorage.com","Zeta":"zeta.tech","Mindtickle":"mindtickle.com","FamPay":"fampay.in","Sarvam AI":"sarvam.ai","Swiggy":"swiggy.com","Freshworks":"freshworks.com","MongoDB":"mongodb.com","Databricks":"databricks.com","Cloudflare":"cloudflare.com","Stripe":"stripe.com","Elastic":"elastic.co","GitLab":"gitlab.com","Coinbase":"coinbase.com","Airbnb":"airbnb.com","Samsara":"samsara.com","Groww":"groww.in","Visa":"visa.com","ServiceNow":"servicenow.com","Bosch":"bosch.com","Western Digital":"westerndigital.com","TCS":"tcs.com","Infosys":"infosys.com","HCLTech":"hcltech.com","Tech Mahindra":"techmahindra.com","Accenture":"accenture.com","Cognizant":"cognizant.com","Wipro":"wipro.com","LTIMindtree":"ltm.com","Google":"google.com","Microsoft":"microsoft.com","Amazon":"amazon.com","Apple":"apple.com"};
  
    const HELP = {
      '': 'Every listed job, including ones that may need experience. Senior and manager roles are not listed.',
      Internship: 'Roles with Intern or Internship in the title.',
      Fresher: 'Roles that ask for no prior experience, or are titled Fresher, Trainee, Graduate, Apprentice or similar.',
      Experienced: 'Roles that ask for at least 1 year of experience.',
      'Not stated': 'No experience requirement found. Read the job description to see if freshers can apply.'
    };
    const FILTERS = { jobCompany: 'company', jobCategory: 'category', jobCity: 'city' };
    const $ = id => document.getElementById(id);
    let jobs = [], level = '', updated = '';
  
    const clean = t => String(t).replace(/^IN_[A-Z0-9]+_/, '').replace(/\s*_\s*/g, ' - ').trim();
  
    // All feed text goes in through textContent, so it is never parsed as HTML.
    function el(tag, cls, text) {
      const node = document.createElement(tag);
      if (cls) node.className = cls;
      if (text) node.textContent = text;
      return node;
    }
    function link(url) {
      const a = el('a', 'career-apply', 'View & apply ↗');
      a.href = url; a.target = '_blank'; a.rel = 'noopener noreferrer';
      return a;
    }
    function row(job) {
      const item = el('div', 'jobs-row'), info = el('div');
      const meta = el('div', 'career-job-meta');
      const label = job.level === 'Not stated' ? 'Experience not stated'
        : job.level === 'Experienced' && job.years ? job.years + '+ years' : job.level;
      meta.append(el('span', '', job.location || 'Location not specified'), el('span', 'career-tag', label));
      info.append(el('strong', '', clean(job.title)), meta);
      item.append(info, link(job.url));
      return item;
    }
    function logo(name) {
      const box = el('span', 'jobs-logo', name.charAt(0));
      if (SITES[name]) {
        const img = el('img');
        img.alt = '';
        img.onload = () => { box.textContent = ''; box.classList.add('has-img'); box.append(img); };
        img.src = 'https://www.google.com/s2/favicons?sz=64&domain=' + SITES[name];
      }
      return box;
    }
    function group(name, list) {
      const card = el('details', 'career-job jobs-company'), summary = el('summary');
      summary.append(logo(name), el('strong', '', name),
        el('span', 'jobs-count', list.length + (list.length > 1 ? ' jobs' : ' job')));
      card.append(summary);
      // Rows are built only when a company is first opened.
      const more = el('button', 'jobs-more', 'Show 10 more');
      more.type = 'button';
      let shown = 0;
      const add = () => {
        more.before(...list.slice(shown, shown + 10).map(row));
        shown += 10;
        more.hidden = shown >= list.length;
      };
      const fill = () => { if (!shown) { card.append(more); add(); } };
      more.addEventListener('click', add);
      card.addEventListener('toggle', fill);
      if ($('jobCompany').value) { fill(); card.open = true; }
      return card;
    }
    function matches() {
      const words = $('jobRole').value.toLowerCase().split(/\s+/).filter(Boolean);
      return jobs.filter(job =>
        (!level || job.level === level) &&
        Object.entries(FILTERS).every(([id, key]) => !$(id).value || job[key] === $(id).value) &&
        words.every(w => clean(job.title).toLowerCase().includes(w)));
    }
    function show() {
      $('jobsHelp').textContent = HELP[level] + ' Always check eligibility before applying.';
      const found = matches(), groups = new Map();
      found.forEach(job => {
        if (!groups.has(job.company)) groups.set(job.company, []);
        groups.get(job.company).push(job);
      });
      const names = [...groups.keys()].sort((a, b) => groups.get(b).length - groups.get(a).length);
      $('jobsResults').replaceChildren(...names.map(n => group(n, groups.get(n))));
      $('jobsStatus').textContent = found.length
        ? found.length + ' openings at ' + names.length + ' companies' + updated
        : 'No openings match. Try another filter.';
    }
  
    $('jobTabs').addEventListener('click', event => {
      const button = event.target.closest('button');
      if (!button) return;
      level = button.dataset.level;
      [...$('jobTabs').children].forEach(b => b.setAttribute('aria-pressed', String(b === button)));
      show();
    });
    Object.keys(FILTERS).forEach(id => $(id).addEventListener('change', show));
    $('jobRole').addEventListener('input', show);
  
    async function load() {
      try {
        const res = await fetch(JOBS_URL, { cache: 'no-cache' });
        if (!res.ok) throw new Error();
        const body = await res.json();
        jobs = body.jobs.filter(j => j && j.company && j.title && String(j.url).startsWith('https://'));
        const date = new Date(body.updated);
        if (Number.isFinite(date.getTime())) {
          updated = ' · updated ' + date.toLocaleString('en-IN', { day: 'numeric', month: 'short', hour: '2-digit', minute: '2-digit' });
        }
        Object.entries(FILTERS).forEach(([id, key]) =>
          [...new Set(jobs.map(j => j[key]).filter(Boolean))].sort().forEach(v => $(id).add(new Option(v, v))));
        // An interview report can link here with ?role=. Use it only if it finds something.
        const role = new URLSearchParams(location.search).get('role');
        if (role) {
          $('jobRole').value = role.slice(0, 120);
          if (!matches().length) $('jobRole').value = '';
        }
        show();
      } catch (_) {
        $('jobsStatus').textContent = 'Jobs could not load. Please refresh later, or use the career pages below.';
      }
    }
    load();
  })();