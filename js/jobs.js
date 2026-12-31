/* Intervyx Recent Jobs: same script as the Intervyx-jobs page. */
(function () {
  if (!authToken) { window.location.href = "/auth"; return; }
  // Change this line if the jobs repository is renamed or moved.
  const JOBS_URL = "https://raw.githubusercontent.com/AnmolPandey9119/Intervyx-jobs/main/jobs.json";
  const $=id=>document.getElementById(id),keys=["company","category","city"];
  let jobs=[],level="",checked="";
  const clean=t=>t.replace(/^IN_[A-Z0-9]+_/,"").replace(/\s*_\s*/g," - ").trim();
  const cap=t=>t.replace(/(^|\s)[a-z]/g,m=>m.toUpperCase());
  function el(tag,cls,text){const e=document.createElement(tag);if(cls)e.className=cls;if(text)e.textContent=text;return e}
  function row(j){
    const r=el("div","job"),info=el("div");
    const meta=el("div","meta",cap(j.location)+" ");
    if(j.level)meta.append(el("span","tag "+(j.level==="Internship"||j.level==="Fresher"?"green":j.level==="Experienced"?"blue":""),j.level==="Not stated"?"Experience not stated":j.level==="Experienced"&&j.years?j.years+"+ years":j.level));
    info.append(el("strong","",clean(j.title)),meta);
    r.append(info);
    if(j.url.startsWith("https://")){
      const a=el("a","btn","View and apply");a.href=j.url;a.target="_blank";a.rel="noopener";r.append(a)}
    return r;
  }
  const SITES={"Razorpay":"razorpay.com","InMobi":"inmobi.com","Rubrik":"rubrik.com","Okta":"okta.com","Zscaler":"zscaler.com","Meesho":"meesho.com","CRED":"cred.club","Paytm":"paytm.com","Atlan":"atlan.com","Netskope":"netskope.com","HighRadius":"highradius.com","Twilio":"twilio.com","Pure Storage":"purestorage.com","Zeta":"zeta.tech","Mindtickle":"mindtickle.com","FamPay":"fampay.in","Sarvam AI":"sarvam.ai","Swiggy":"swiggy.com","Freshworks":"freshworks.com","MongoDB":"mongodb.com","Databricks":"databricks.com","Cloudflare":"cloudflare.com","Stripe":"stripe.com","Elastic":"elastic.co","GitLab":"gitlab.com","Coinbase":"coinbase.com","Airbnb":"airbnb.com","Samsara":"samsara.com","Groww":"groww.in","Visa":"visa.com","ServiceNow":"servicenow.com","Bosch":"bosch.com","Western Digital":"westerndigital.com","TCS":"tcs.com","Infosys":"infosys.com","HCLTech":"hcltech.com","Tech Mahindra":"techmahindra.com","Accenture":"accenture.com","Cognizant":"cognizant.com","Wipro":"wipro.com","LTIMindtree":"ltm.com","Google":"google.com","Microsoft":"microsoft.com","Amazon":"amazon.com","Apple":"apple.com"};
  function logo(name){
    const s=el("span","logo",name[0]);
    s.style.background="hsl("+[...name].reduce((n,c)=>n*31+c.charCodeAt(0),7)%360+" 55% 42%)";
    if(SITES[name]){
      const i=el("img");i.alt="";i.loading="lazy";
      i.onload=()=>{s.textContent="";s.style.background="#fff";s.append(i)};
      i.src="https://www.google.com/s2/favicons?sz=64&domain="+SITES[name];
      i.loading="eager";
    }
    return s;
  }
  function group(name,list){
    const d=el("details","card"),s=el("summary");
    s.append(logo(name),el("strong","",name),el("span","count",list.length+(list.length>1?" jobs":" job")));
    d.append(s);
    // build the job rows only when the company is first opened
    const more=el("button","more","Show 10 more");
    let shown=0;
    const add=()=>{more.before(...list.slice(shown,shown+10).map(row));shown+=10;more.hidden=shown>=list.length};
    more.addEventListener("click",add);
    const fill=()=>{if(!shown){d.append(more);add()}};
    d.addEventListener("toggle",fill);
    if($("company").value){fill();d.open=true}
    return d;
  }
  const HELP={
    "":"Every job listed here, including ones that may need experience. Senior and manager roles are not listed.",
    Internship:"Roles with Intern or Internship in the title.",
    Fresher:"Roles that ask for no prior experience, or are titled Fresher, Trainee, Graduate, Apprentice or similar.",
    Experienced:"Roles that ask for at least 1 year of experience.",
    "Not stated":"Other roles: we could not find an experience requirement. Read the job description to see if freshers can apply.",
  };
  function show(){
    $("help").textContent=HELP[level]+" Always check eligibility before applying.";
    const found=jobs.filter(j=>(!level||j.level===level)&&keys.every(k=>!$(k).value||j[k]===$(k).value));
    const groups={};
    found.forEach(j=>(groups[j.company]=groups[j.company]||[]).push(j));
    const names=Object.keys(groups).sort((a,b)=>groups[b].length-groups[a].length);
    $("list").replaceChildren(...names.map(n=>group(n,groups[n])));
    $("status").textContent=found.length?found.length+" openings at "+names.length+" companies"+checked:"No openings match. Try another filter.";
  }
  keys.forEach(k=>$(k).addEventListener("change",show));
  $("tabs").addEventListener("click",e=>{
    const b=e.target.closest("button");if(!b)return;
    level=b.dataset.level;
    [...$("tabs").children].forEach(x=>x.setAttribute("aria-pressed",x===b));
    show();
  });
  fetch(JOBS_URL,{cache:"no-store"}).then(r=>{if(!r.ok)throw 0;return r.json()}).then(d=>{
    jobs=d.jobs;
    // jobs saved by an older updater have old level names
    jobs.forEach(j=>{
      if(["Internship","Fresher","Experienced","Not stated"].includes(j.level))return;
      const t=j.title.replace(/_/g," ");
      j.level=/\bintern(ship)?\b/i.test(t)?"Internship":j.level==="Intern or fresher"?"Fresher":"Not stated";
    });
    keys.forEach(k=>[...new Set(jobs.map(j=>j[k]).filter(Boolean))].sort().forEach(v=>$(k).add(new Option(v,v))));
    show();
  }).catch(()=>$("status").textContent="Jobs could not load. Please refresh later.");
  })();