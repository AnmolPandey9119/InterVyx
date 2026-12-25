/* Derive a practical learning plan from existing feedback, not a second AI call.
   All destinations are curated constants; feedback is escaped and never sent
   to external learning sites. This also works with old saved reports. */
(function (root) {
  'use strict';
  const resource = (label, url) => ({label, url});
  const swayam = resource('SWAYAM — course catalogue', 'https://swayam.gov.in/');
  const questionBank = resource('Intervyx question bank', '/questionbank');
  const topics = [
    { pattern: /\b(sql|database|databases|dbms|joins?|normalization|normalisation|query optimization)\b/i,
      title: 'Database and SQL', study: 'Revise SELECT, filtering, joins, grouping and basic relational design. Focus on the database concept named in your feedback.',
      practice: 'Create two small tables and write five queries, including a join and an aggregate. Explain the result and why the query works.',
      links: [resource('SQLBolt interactive lessons', 'https://sqlbolt.com/'), swayam] },
    { pattern: /\b(dsa|algorithms?|data structures?|arrays?|linked lists?|trees?|graphs?|recursion|sorting|searching|complexity|dynamic programming|two pointers|hashing|edge cases)\b/i,
      title: 'Data structures and problem solving', study: 'Review the named data structure or algorithm, then trace its steps and time/space complexity.',
      practice: 'Solve three easy problems and one medium problem. Test empty, duplicate and boundary inputs; explain your approach aloud.',
      links: [resource('Intervyx coding round', '/coding'), resource('MIT OpenCourseWare — algorithms', 'https://ocw.mit.edu/courses/6-006-introduction-to-algorithms-fall-2011/')] },
    { pattern: /\b(python|pandas|numpy)\b/i,
      title: 'Python', study: 'Revise the specific Python concept in the feedback using the tutorial; pay attention to data types, functions and exceptions.',
      practice: 'Write a short script using the concept, refactor it into functions and test three inputs.',
      links: [resource('Official Python tutorial', 'https://docs.python.org/3/tutorial/'), resource('Intervyx coding round', '/coding')] },
    { pattern: /\b(java|oop|object.oriented|polymorphism|inheritance|encapsulation|abstraction)\b/i,
      title: 'Java and object-oriented concepts', study: 'Review the concept named in the feedback; compare class, object, inheritance, interfaces and composition where relevant.',
      practice: 'Build a two-class example and explain its design choices, limitations and one alternative.',
      links: [resource('Dev.java learning', 'https://dev.java/learn/'), resource('Intervyx coding round', '/coding')] },
    { pattern: /\b(html|css|javascript|react|frontend|front.end|web development|dom|api|rest|http)\b/i,
      title: 'Web development and APIs', study: 'Review the specific web concept in the feedback and work through its fundamentals in MDN.',
      practice: 'Build a small page or API client that demonstrates the concept. Test loading, failure and success cases, then explain the code.',
      links: [resource('MDN web development learning', 'https://developer.mozilla.org/en-US/docs/Learn_web_development'), resource('Intervyx coding round', '/coding')] },
    { pattern: /\b(operating systems?|os concepts|networking|networks?|system design|distributed systems?|cloud|cybersecurity|security)\b/i,
      title: 'Computer science fundamentals', study: 'Find the relevant topic in an introductory systems, networking or security course. Write down the definition, trade-offs and one use case.',
      practice: 'Draw a clear diagram or walk through a realistic scenario; explain why your chosen design works and where it fails.',
      links: [resource('NPTEL courses', 'https://nptel.ac.in/courses'), swayam] },
    { pattern: /\b(excel|spreadsheet|power bi|tableau|analytics|data analysis|visualization|visualisation|dashboard|statistics|machine learning|regression)\b/i,
      title: 'Data and analytics', study: 'Revise the specific tool or statistical concept; practise cleaning, summarising and interpreting a small data set.',
      practice: 'Build a small analysis, produce a chart or summary table and explain two actionable insights and their limitations.',
      links: [resource('Microsoft Learn', 'https://learn.microsoft.com/training/'), swayam] },
    { pattern: /\b(aptitude|percentage|percentages|probability|ratios?|arithmetic|quantitative|numerical|reasoning|time and work)\b/i,
      title: 'Aptitude and reasoning', study: 'Review the relevant formula and solve worked examples before moving to timed practice.',
      practice: 'Complete 10 questions on the weak topic, record mistakes and repeat until you can explain each solution.',
      links: [resource('Intervyx aptitude test', '/aptitude'), resource('Khan Academy math', 'https://www.khanacademy.org/math')] },
    { pattern: /\b(finance|financial|accounting|valuation|balance sheet|cash flow|investment|banking|npv|irr|budget)\b/i,
      title: 'Finance and business fundamentals', study: 'Search for the exact finance or accounting concept in the course catalogue. Revise its definition, calculation and business interpretation.',
      practice: 'Work a numerical example or case, explain assumptions and discuss a practical implication.',
      links: [swayam, resource('NPTEL management courses', 'https://nptel.ac.in/courses')] },
    { pattern: /\b(marketing|sales|seo|branding|customer acquisition|campaign|digital marketing|market research|conversion)\b/i,
      title: 'Marketing and commercial understanding', study: 'Study the named marketing topic and use a real product or campaign to connect the concept to measurable results.',
      practice: 'Prepare a mini case with audience, objective, action, metric and recommendation.',
      links: [resource('Google Skillshop', 'https://skillshop.withgoogle.com/'), swayam] },
    { pattern: /\b(governance|constitution|current affairs|public administration|policy|ethics|government|upsc|ssc)\b/i,
      title: 'Government and public-service preparation', study: 'Revise the specific subject using official notices and a suitable course. Separate facts from your personal interpretation.',
      practice: 'Prepare a two-minute response to a case or issue; cite a verified source and explain the trade-offs.',
      links: [resource('Press Information Bureau', 'https://pib.gov.in/'), swayam] },
    { pattern: /\b(resume|cv|projects?|portfolio|experience|achievement|examples?|metrics|impact|accomplishment)\b/i,
      title: 'Project and experience storytelling', study: 'Choose a genuine project or experience. Clarify your role, choices, obstacles and measurable result; do not invent evidence.',
      practice: 'Prepare two STAR examples (Situation, Task, Action, Result) and practise follow-up questions about your contribution.',
      links: [resource('Intervyx ATS resume check', '/ats'), questionBank] },
    { pattern: /\b(communication|clarity|clearer|confidence|fluency|english|grammar|speaking|articulation|structured|structure|concise|behavioral|behavioural|star|teamwork|leadership|hesitation|filler)\b/i,
      title: 'Communication and interview delivery', study: 'Practise short, structured answers: lead with the point, support it with an example, then conclude. Work on the specific delivery issue in your feedback.',
      practice: 'Record three 60–90 second answers; listen for unclear wording and filler words, then repeat them with a clearer structure.',
      links: [resource('British Council speaking practice', 'https://learnenglish.britishcouncil.org/skills/speaking'), questionBank] },
    { pattern: /\b(coding|programming|debugging|test cases|syntax|code)\b/i,
      title: 'Coding practice', study: 'Revise the stated programming concept and the mistakes you made; trace a worked example before writing code.',
      practice: 'Implement the solution, run at least three ordinary and boundary cases and explain the logic.',
      links: [resource('Intervyx coding round', '/coding'), swayam] }
  ];
  const fallback = {
    title: 'Targeted revision', study: 'Extract the exact topic mentioned in this gap. Find the relevant module in the course catalogue or ask your faculty mentor for the appropriate chapter.',
    practice: 'Write a short definition, one worked or real-world example and one limitation. Re-answer the relevant interview question without notes.',
    links: [swayam, questionBank]
  };
  const esc = s => String(s ?? '').replace(/[&<>"']/g, c => ({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c]));
  function planFor(feedback) {
    if (!feedback || feedback.overall_score == null || feedback.hiring_recommendation === 'Not Evaluated')
      return {status:'unassessed', steps:[]};
    const gaps = Array.isArray(feedback.areas_to_improve) ? feedback.areas_to_improve.filter(v => typeof v === 'string' && v.trim()).map(v => v.trim()) : [];
    if (gaps.some(gap => /no responses were given|no answers? (?:was|were) (?:given|provided)|nothing to evaluate/i.test(gap)))
      return {status:'no_answers', steps:[]};
    return {status:gaps.length ? 'ready' : 'no_gaps', steps:[...new Set(gaps)].map(gap => {
      const topic = topics.find(t => t.pattern.test(gap)) || fallback;
      return {gap, title:topic.title, study:topic.study, practice:topic.practice, links:topic.links};
    })};
  }
  function linkMarkup(link) {
    const external = link.url.startsWith('https://');
    return `<a href="${esc(link.url)}"${external ? ' target="_blank" rel="noopener noreferrer"' : ''}>${esc(link.label)}${external ? ' ↗' : ''}</a>`;
  }
  function render(feedback, options = {}) {
    const plan = planFor(feedback);
    const role = typeof options.role === 'string' ? options.role.trim().slice(0, 120) : '';
    const jobHref = role && options.sector !== 'government' ? '/jobs?role=' + encodeURIComponent(role) : '/jobs';
    const jobsLink = `<a class="career-link" href="${esc(jobHref)}">Explore recent job opportunities</a>`;
    const messages = {
      unassessed:'This interview has no reliable scored feedback yet. Review your answers or retake the interview to receive a targeted improvement plan.',
      no_answers:'No answers were available to assess. Practise three questions from the question bank, give a genuine response to each, then retake the interview.',
      no_gaps:'No specific gaps were recorded in this report. Review your answers with a mentor and practise a more challenging round.'
    };
    const steps = plan.steps.map((step, index) => `<article class="learning-step">
      <h3>${index+1}. ${esc(step.title)}</h3>
      <p class="learning-gap"><span class="learning-label">Interview gap:</span> ${esc(step.gap)}</p>
      <p><strong>Study:</strong> ${esc(step.study)}</p>
      <div class="learning-links">${step.links.map(linkMarkup).join('')}</div>
      <p><strong>Practice:</strong> ${esc(step.practice)}</p>
    </article>`).join('');
    return `<section class="learning-plan" aria-label="Personal learning plan">
      <h2>Fix your interview gaps</h2>
      ${plan.status === 'ready' ? '<p class="career-muted">A suggested study and practice plan based on the areas to improve in this report. Work through one gap at a time; course availability and fees may vary.</p>' + steps
      : `<p class="career-muted">${messages[plan.status]}</p><div class="learning-links">${linkMarkup(questionBank)}</div>`}
      <p class="learning-action"><strong>Check your progress:</strong> Repeat the same interview role after practice and compare the relevant answers and scores with this report.</p>
      <div class="learning-links"><a href="/interview">Practise another interview</a>${jobsLink}</div>
    </section>`;
  }
  root.IntervyxLearning = {planFor, render};
  if (typeof module !== 'undefined' && module.exports) module.exports = root.IntervyxLearning;
})(typeof window !== 'undefined' ? window : globalThis);
