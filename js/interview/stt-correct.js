// ════════════════════════════════════════════════════════════════════
// STT CORRECTION ENGINE  (window.SttFix)
//
// The browser's speech recogniser is trained on everyday English, so
// technical words and Indian-accented speech come out wrong:
//   "get her" (GitHub)  "wave development" (web development)
//   "power bhi" (Power BI)  "wife coding" (vibe coding)  "cloud" (Claude)
//   "vacant developer" (backend developer)  "DG form" (DigiFarm)
//
// Four layers, all deterministic and instant (no extra API call):
//   1. Context-gated ALIASES — a mishearing is only rewritten when the
//      surrounding words make the tech meaning likely. "cloud" stays
//      "cloud" next to AWS/Azure, "my wife" stays "my wife".
//   2. SESSION VOCABULARY — names/tools/projects pulled from THIS
//      candidate's resume, JD and job title (DigiFarm, their college,
//      their stack). Heard words that sound like them are snapped to the
//      real spelling, using a phonetic skeleton that ignores vowels and
//      treats b/p, d/t, g/k, f/v, s/z as the same sound.
//   3. SPELLED-OUT ACRONYMS — "a p i", "s q l", "c i c d" -> API, SQL, CI/CD.
//   4. DEVANAGARI — on hi-IN the engine often writes tech words in Hindi
//      script ("गिटहब"); these are mapped back to the Latin term.
//
// Also exposes scoreAlternative() so speech.js can pick, out of the
// engine's n-best list, the alternative that best fits the vocabulary.
// Classic global script (no modules), must load BEFORE speech.js.
// ════════════════════════════════════════════════════════════════════
(function (root) {
    'use strict';
  
    // ───────────────────────── word lists ─────────────────────────
    const W = (s) => s.split(/\s+/).filter(Boolean);
  
    // Function words: never rewritten by fuzzy rules, never vocabulary.
    const FUNCTION_WORDS = new Set(W(`a an the and or but if so as at by for in of on to up out off over
      is are was were be been being am do does did done have has had having i me my mine we us our ours you your
      yours he him his she her hers it its they them their theirs this that these those there here what which who
      whom whose when where why how not no yes can could will would shall should may might must just very also
      than then too with without from into onto about after before during while because since until again once
      all any both each few more most other some such only own same`));
  
    // Ordinary English words (plus resume-section words). Fuzzy matching
    // never rewrites these on its own — only a context-gated alias may.
    const COMMON = new Set([...FUNCTION_WORDS, ...W(`
      experience education skills skill projects project summary objective profile work company companies
      university college school bachelor bachelors master masters degree certification certifications
      achievements achievement languages language present current currently january february march april june
      july august september october november december monday tuesday wednesday thursday friday saturday sunday
      technology technologies engineer engineering developer development intern internship role roles team teams
      manager lead senior junior associate analyst consultant designer
      good great best better bad new old big small long short high low first second third last next previous
      many much little less lot lots time times year years month months day days week weeks hour hours minute
      people person man woman men women boy girl child children family friend friends wife husband mother father
      brother sister home house office city country world life job jobs career field area areas level levels
      thing things way ways part parts point points case cases problem problems solution solutions question
      questions answer answers idea ideas plan plans goal goals result results reason reasons example examples
      system systems service services process processes product products customer customers client clients user
      users data information report reports meeting meetings task tasks issue issues change changes support
      business market marketing sales finance financial bank banking account accounts money cost price value
      make made making take took taken taking give gave given giving get got getting go went gone going come came
      coming see saw seen seeing know knew known knowing think thought thinking want wanted need needed use used
      using work worked working try tried trying ask asked asking tell told telling call called calling feel felt
      become became leave left put keep kept let begin began start started starting help helped helping show
      showed run ran running move moved moving live lived living believe bring brought happen happened write
      wrote written writing provide provided sit stood lose lost pay paid meet met include included continue
      set learn learned learning change changed lead led understand understood watch watched follow followed stop
      stopped create created creating speak spoke read allow allowed add added spend spent grow grew open opened
      walk walked win won offer offered remember remembered love loved consider considered appear appeared buy
      bought wait waited serve served die died send sent expect expected build built building stay stayed fall fell
      cut reach reached kill remain remained suggest raise pass sell require report decide decided pull
      good well also back even still every found find look looked looking like likes liked really actually
      basically totally mostly mainly mostly yeah okay ok sure maybe perhaps probably definitely
      one two three four five six seven eight nine ten hundred thousand million
      web wave wavy vibe vibes vacant position positions expose exposed exposure
      cloud clouds code coder coding codes check checks checking
      nation notion motion potion lotion station ration native national
      angle angler angel angular flutter flatter matter latter letter better butter
      spring sprint string strong straight street stream strength struggle structure
      react reaction reactive reactor action active actor factor figure figures filter
      server serve serving serial series session sessions secure security select selection
      model models mode modes module modules mobile modern model
      board bored brand branch branches bridge broad brought budget bug bugs
      flask flash class classes clash clear clean clever click clock close closed
      docker doctor dock docs doc document documents documentation
      python pipeline pipe pipes pilot paste patch path paths pattern patterns
      node nodes note notes notice notion novel null number numbers
      mongo mango monkey money monitor monitors mouse
      kafka coffee copy copies core cores corner corners
      swift sweet switch switches sword
      redis reddish radius radio range ranges rapid rate rates ratio ratios
      java jar jazz jam jump jumps junior
      scale scales scene scenes schedule scope score scores screen screens script scripts
      linux linen lines linear link links list lists little
      oracle origin original orders order ordered organise organize organization
      tableau table tables tablet tablets tailor tail tall tank
      excel excellent except exception exceptions exchange exercise exercises
      figma figure figures final finally finance finish finished
      stack stacks staff stage stages stand standard standards star start starts state states
      tensor tense tension term terms test tests testing text texts
      vue view views viewer visual visuals voice
      git gift gifts give gives
      hub hubs hug huge human humans hundred
      word words wore world worth would write
      exposition expositions`)]);
  
    // Cue lists reused by several aliases
    const GIT_CUES = W(`repo repos repository repositories commit commits committed push pushed pushing pull
      pulled pulling branch branches merge merged merging clone cloned cloning fork forked forking version control git
      gitlab bitbucket readme pr prs pipeline ci cd ci/cd actions deploy deployed deployment portfolio collaboration
      collaborate collaborating`);
    const GIT_REJECT_NEXT = W(`to a an the some something anything everything out done ready there back home together
      more my your his their our this that what one it`);
    const WEB_NEXT = W(`development developer developers dev design designer designers designing application
      applications app apps site sites page pages server servers browser browsers scraping scraper scrapers
      technology technologies framework frameworks hosting socket sockets service services api apis crawler
      crawling security accessibility components component stack programming based portal project projects
      platform platforms interface request requests content template templates layout`);
    const VIBE_NEXT = W(`coding code coded coder coders developer developers development programming engineer
      engineering check vibes product products prototype prototypes prototyping session sessions testing tool
      tools apps app project projects stack workflow`);
    const BACKEND_CUES = W(`developer developers development engineer engineers engineering api apis server servers
      services service logic frontend front fullstack full stack database databases node nodejs django flask spring
      java python express framework frameworks architecture integration role intern internship team technologies
      technology side work code coding code worked working experience handled handling responsible`);
    const FRONTEND_CUES = BACKEND_CUES;
    const LLM_CUES = W(`chatgpt gpt gemini copilot llm llms ai prompt prompts prompting anthropic sonnet opus haiku
      model models cursor codex agentic agent agents vibe assistant assistants chatbot chatbots generative genai
      openai perplexity deepseek mistral llama coding code tools tool`);
    const CLOUD_ANTI = W(`aws azure gcp google amazon cloudflare hosted hosting deploy deployed deployment
      storage computing infrastructure native migration provider providers platform platforms saas iaas paas
      serverless devops kubernetes docker s3 ec2 lambda bucket buckets instance instances virtual vm vms
      public private hybrid multi services service server servers region regions architect architecture
      certified certification solutions engineer`);
    const POWERBI_CUES = W(`dashboard dashboards report reports dax tableau excel data visualization
      visualisation visualizations analytics bi microsoft query etl sql desktop datasets dataset reporting
      charts chart insights`);
  
    // ───────────────────────── alias table ─────────────────────────
    // E(canonical, [heard variants], gate)
    // gate (all optional):
    //   nextOnly   next word MUST be one of these
    //   next       next word is one of these -> accept immediately
    //   prev       previous word is one of these -> counts as a positive cue
    //   prevNot    previous word is one of these -> reject
    //   cue        any of these within ±win words -> positive cue
    //   anti       any of these within ±win words -> reject (unless `next` hit)
    //   win        window size (default 6)
    // No cue/prev/nextOnly => always rewritten.
    // A canonical that already appears in the candidate's own resume/JD
    // counts as a positive cue (the candidate really does use that tool).
    const ENTRIES = [];
    function E(canon, aliases, gate) {
      ENTRIES.push({ canon, aliases: aliases.map(a => a.toLowerCase()), gate: gate || null });
    }
  
    // — the mishearings reported by users —
    E('GitHub', ['get hub', 'git hub', 'get hubs', 'git hubs', 'get-hub', 'giant hub', 'get up hub']);
    E('GitHub', ['get her', 'git her', 'get hab', 'git hab', 'get hup'], {
      cue: GIT_CUES, prev: W('on in from via using through my and or at used use with into for over'),
      prevNot: W('i we you they he she to will would can could should must please let lets just'),
      rejectNext: GIT_REJECT_NEXT, win: 6
    });
    E('GitHub', ['get up', 'git up'], {
      cue: GIT_CUES, prevNot: W('i we you they he she to will would can could should must please let lets just and'),
      rejectNext: W('early late and from at now there here with to in on for by the a an before after again quickly slowly running speed'),
      noSession: true, win: 5
    });
    E('web', ['wave', 'wavy', 'wee b', 'wep'], { nextOnly: WEB_NEXT });
    E('Power BI', ['power bhi', 'power b i', 'power be i', 'power bee i', 'power bee eye', 'power b eye',
      'power bi', 'powerbi', 'power bhai', 'power bay i', 'power b.i', 'power b.i.', 'power bia']);
    E('Power BI', ['power by', 'power bye', 'power bee', 'power be', 'power b', 'power bay', 'power bi.'], {
      cue: POWERBI_CUES, win: 5
    });
    E('exposition', ['is position', 'ex position', 'x position', 'expo sition', 'ex-position', 'ex positions'], {
      prev: W(`the a an of in during after before for by with strong good great long brief detailed short my his her
        their our your entire whole initial clear poor weak`),
      prevNot: W('this that it what which where who there here he she'),
      win: 3
    });
    E('Claude', ['clod', 'claud', 'clawed', 'clawd', 'cloude', 'clode', 'clowd'], { cue: LLM_CUES, anti: CLOUD_ANTI, win: 6 });
    E('Claude', ['cloud'], {
      next: W('code sonnet opus haiku ai desktop 3 4 4.5 api artifacts projects'),
      cue: LLM_CUES, anti: CLOUD_ANTI, win: 6
    });
    E('vibe', ['wife', 'vive', 'wibe', 'vibhe'], { nextOnly: VIBE_NEXT });
    E('backend', ['vacant', 'back and', 'bacand', 'back-and'], { cue: BACKEND_CUES, win: 5, nextOnly: null });
    E('frontend', ['front and', 'frunt end', 'front-and'], { cue: FRONTEND_CUES, win: 5 });
    E('backend', ['back end', 'bac end', 'back-end']);
    E('frontend', ['front end', 'front-end']);
    E('full-stack', ['full stack', 'fullstack', 'full-stack']);
  
    // — languages / frameworks / libraries —
    E('JavaScript', ['java script', 'java scripts', 'javascripts', 'jawa script', 'java scrip']);
    E('TypeScript', ['type script', 'type scripts', 'typescripts', 'tight script']);
    E('Node.js', ['node js', 'node jazz', 'no js', 'nodejs', 'node.js', 'node jay s', 'node j s', 'node jas']);
    E('Next.js', ['next js', 'next jazz', 'nextjs', 'next jay s', 'next j s']);
    E('React.js', ['react js', 'react jazz', 'reactjs', 'react jay s', 'react j s']);
    E('Vue.js', ['vue js', 'view js', 'view jazz', 'vuejs', 'vue jay s', 'view j s']);
    E('Express.js', ['express js', 'express jazz', 'expressjs', 'express jay s']);
    E('Django', ['jango', 'django', 'd jango', 'dee jango', 'zango']);
    E('FastAPI', ['fast api', 'fast a p i', 'fast epi', 'fast ap i', 'fastapi']);
    E('Flask', ['flask'], { prev: W('using in with python flask') });
    E('NumPy', ['numb pie', 'num pie', 'numpy', 'numb pi', 'num py', 'number pie', 'num pi']);
    E('Pandas', ['pandas'], { cue: W('dataframe dataframes numpy python data csv library import'), prev: W('using in with python') });
    E('Matplotlib', ['matt plot lib', 'mat plot lib', 'matplot lib', 'math plot lib', 'matplotlib']);
    E('TensorFlow', ['tensor flow', 'tensorflow', 'tense or flow', 'tensor flo']);
    E('PyTorch', ['pie torch', 'pi torch', 'python torch', 'py torch', 'pytorch', 'pie touch', 'pie torch']);
    E('scikit-learn', ['sky kit learn', 'psychic learn', 'sci kit learn', 'scikit learn', 'sk learn', 'sai kit learn', 'cycle learn', 'scikit-learn']);
    E('OpenCV', ['open cv', 'open c v', 'open see v', 'opencv']);
    E('Hugging Face', ['hugging face', 'hugging phase', 'hugging faces']);
    E('LangChain', ['lang chain', 'long chain', 'lan chain', 'langchain', 'lang train']);
    E('Streamlit', ['stream lit', 'streamlit', 'stream let']);
    E('Jupyter', ['jupiter notebook', 'jupiter notebooks', 'jupyter']);
    E('Google Colab', ['google collab', 'google colab', 'google call lab', 'google colaboratory']);
    E('Kaggle', ['cargo'], { cue: W('competition competitions dataset datasets notebook notebooks data ml machine learning titanic'), win: 5 });
    E('Kotlin', ['cotlin', 'cot lin']);
    E('Flutter', ['flatter'], { cue: W('app apps dart mobile android ios cross platform widgets'), win: 5 });
    E('Spring Boot', ['spring boot', 'spring boat', 'spring but', 'spring boots', 'spring boo']);
    E('Hibernate', ['hibernate'], { cue: W('jpa orm spring java database entity'), win: 6 });
    E('Angular', ['angler', 'angula', 'angle ar', 'angular'], { cue: W('typescript frontend front end framework component components rxjs ng js'), win: 6 });
    E('Svelte', ['svelt', 'swelt'], { cue: W('react vue angular framework frontend component sveltekit'), win: 4 });
    E('Tailwind CSS', ['tail wind css', 'tailwind css', 'tail wind', 'tailwind', 'tail wing']);
    E('Bootstrap', ['boot strap', 'boots trap', 'boot strip'], { cue: W('css html responsive framework ui frontend front end'), win: 6 });
    E('jQuery', ['j query', 'jay query', 'jquery', 'j queries']);
    E('AJAX', ['a jax', 'ajax']);
    E('GraphQL', ['graph q l', 'graph ql', 'graph quail', 'graphql', 'graph queue l', 'graph kl']);
    E('REST API', ['rest a p i', 'rest api', 'restful api', 'rest epi', 'arrest api', 'rest ap i', 'rest e p i']);
    E('RESTful', ['rest full'], { cue: W('api apis service services web') });
    E('OAuth', ['o auth', 'oh auth', 'oauth', 'o off', 'oh off']);
    E('JWT', ['j w t', 'jot token', 'jwt', 'j double u t', 'jay w t']);
    E('WebSocket', ['web socket', 'web sockets', 'websocket', 'wave socket', 'wave sockets']);
    E('WebRTC', ['web r t c', 'web rtc', 'web are t c', 'webrtc']);
    E('JSON', ['jason'], { nextOnly: W('file files format data response responses object objects parsing parse web token tokens schema api') });
    E('JSON', ['j son', 'jay son']);
    E('SQL', ['sequel', 'sea quel', 'sequal'], { cue: W('database query queries table tables join joins mysql postgres postgresql server data select'), win: 6 });
    E('MySQL', ['my sequel', 'my s q l', 'my sql', 'my sequal', 'mysql', 'my sea quel']);
    E('PostgreSQL', ['post grass', 'postgres q l', 'post gress', 'postgres sql', 'postgress', 'post gres q l', 'postgre sql', 'postgresql', 'post grass q l', 'postgres s q l']);
    E('SQLite', ['sequel lite', 'sql lite', 'sq lite', 'sqlite', 's q lite', 'sequel light', 'sea quel lite']);
    E('NoSQL', ['no sequel', 'no sql', 'no s q l', 'nosql', 'no sea quel']);
    E('MongoDB', ['mongo db', 'mongo d b', 'mango db', 'mongodb', 'mongo dee bee', 'mongo be', 'mongo deb']);
    E('Redis', ['red is', 'reddis', 'redis'], { cue: W('cache caching database memory key value queue session sessions'), win: 5 });
    E('Elasticsearch', ['elastic search', 'elasticsearch', 'elastic sir']);
    E('Kafka', ['kafka', 'cafka', 'calf ka', 'kaf ka'], { cue: W('stream streaming event events queue messaging broker topic topics consumer producer'), win: 6 });
    E('RabbitMQ', ['rabbit m q', 'rabbit mq', 'rabbitmq', 'rabbit emcue']);
    E('Firebase', ['fire base', 'firebase', 'fire bass', 'fire basis']);
    E('Supabase', ['super base', 'supabase', 'soup a base', 'super bass'], { cue: W('database auth backend postgres firebase storage realtime'), win: 6 });
    E('Vercel', ['versel', 'vercell', 'vercel', 'ver sell', 'for sell', 'ver cell']);
    E('Netlify', ['net lify', 'netlify', 'net life i', 'net li fy']);
    E('Heroku', ['her oh coo', 'hero cu', 'heroku', 'hero coo', 'her o ku']);
    E('Render', ['render'], { prev: W('on deployed hosted using via with'), cue: W('deployed hosted backend free tier'), win: 3, nextOnly: null });
    E('NGINX', ['engine x', 'engine ex', 'nginx', 'n ginx', 'en jinx', 'engine next']);
    E('Linux', ['line ux', 'linux', 'lie nux', 'linus'], { cue: W('ubuntu os command terminal server shell bash kernel operating system'), win: 5 });
    E('Ubuntu', ['a bun two', 'ubuntu', 'oo boon too', 'a boon too', 'oh boon too']);
    E('Docker', ['doctor'], { cue: W('container containers containerized containerised containerize containerizing containerization image images compose kubernetes deploy deployment dockerfile devops'), win: 5 });
    E('Kubernetes', ['cuban eddies', 'cuban etes', 'cuber netties', 'cuber nettes', 'cube ernetes', 'kuber netes', 'cubernetes', 'kubernetes', 'kubernetties', 'kuber netties', 'cuban netties', 'coober netties', 'kubernets', 'k eight s', 'k 8 s']);
    E('Terraform', ['terra form', 'terraform', 'tera form']);
    E('Ansible', ['and sibal', 'ansible', 'and civil', 'an sible'], { cue: W('devops automation playbook playbooks configuration infrastructure'), win: 5 });
    E('Jenkins', ['jenkins', 'jen kins', 'jenkin'], { cue: W('ci cd ci/cd pipeline pipelines build builds devops'), win: 5 });
    E('Git', ['get'], {
      both: true,
      prev: W('using use used with via in on and'),
      cue: W('commit commits push pull branch branches merge clone repo repository repositories github gitlab version control checkout rebase stash'),
      next: W('commit push pull merge clone checkout rebase stash status log diff branch hub'),
      win: 5
    });
    E('GitLab', ['get lab', 'git lab', 'gitlab', 'get lap', 'git lap']);
    E('Bitbucket', ['bit bucket', 'bitbucket', 'bit buckets']);
    E('Jira', ['jira', 'gira', 'jeera', 'dheera'], { cue: W('ticket tickets sprint scrum agile board boards backlog task tasks issue issues atlassian confluence'), win: 5 });
    E('Postman', ['post man', 'postman'], { cue: W('api apis testing request requests collection collections endpoint endpoints'), win: 6 });
    E('Swagger', ['swagger', 'swag ger', 'swagger ui']);
    E('Selenium', ['selenium', 'so lenium', 'celenium', 'sel enium', 'silenium'], { cue: W('automation testing test tests webdriver qa'), win: 6 });
    E('VS Code', ['v s code', 'vs code', 'visual studio code', 'vs coat', 'we s code', 'v s coat', 'vscode']);
    E('IntelliJ', ['intelli j', 'intelligent j', 'intellij', 'intel i j', 'intelli jay']);
    E('PyCharm', ['pie charm', 'py charm', 'pycharm', 'pi charm']);
    E('Figma', ['figma', 'fig ma', 'figure ma', 'fig mah'], { cue: W('design designer ui ux prototype wireframe wireframes mockup mockups'), win: 6 });
    E('Tableau', ['tableau', 'table oh', 'table au', 'tab low', 'tab blow'], { cue: W('dashboard dashboards visualization visualisation power bi data report reports'), win: 6 });
    E('Excel', ['excel'], { cue: W('pivot vlookup formulas formula spreadsheet spreadsheets macros'), win: 5 });
    E('Looker Studio', ['looker studio', 'locker studio', 'looker']);
    E('Apache Spark', ['apache spark', 'a patchy spark', 'apache park']);
    E('Hadoop', ['hadoop', 'ha do p', 'had oop', 'hadoop.']);
    E('Airflow', ['air flow', 'airflow'], { cue: W('dag dags pipeline pipelines etl orchestration apache data'), win: 6 });
    E('Snowflake', ['snow flake', 'snowflake'], { cue: W('data warehouse sql cloud database'), win: 6 });
    E('Databricks', ['data bricks', 'databricks', 'data brix']);
    E('BigQuery', ['big query', 'bigquery', 'big quarry']);
    E('AWS', ['a w s', 'a double u s', 'a w es', 'aws', 'a dubya s']);
    E('GCP', ['g c p', 'gcp', 'g c b']);
    E('EC2', ['e c two', 'e c 2', 'ec two', 'ec 2', 'easy two', 'easy 2', 'e c to']);
    E('S3', ['s three', 's 3', 'ess three', 'ess 3']);
    E('Lambda', ['lambda'], { cue: W('aws serverless function functions api gateway'), win: 5 });
    E('Azure', ['as your', 'azure', 'a jure', 'azzure'], { cue: W('microsoft devops functions vm vms aws gcp subscription active directory'), win: 5 });
    E('CI/CD', ['c i c d', 'ci cd', 'ci slash cd', 'cicd', 'c i slash c d', 'see i see d', 'cee eye cee dee']);
    E('DevOps', ['dev ops', 'devops', 'dev oops']);
    E('MLOps', ['m l ops', 'ml ops', 'mlops', 'em el ops']);
    E('OOP', ['o o p', 'o o ps', 'oops concepts', 'oop'], null);
    E('API', ['a p i', 'epi', 'a pi', 'ay pee eye', 'a p y'], { cue: W('rest restful endpoint endpoints request requests response http json call calls build built integrate integration third party backend'), win: 4 });
    E('SDK', ['s d k', 'sdk', 'ess dee kay']);
    E('JVM', ['j v m', 'jvm', 'jay v m']);
    E('SaaS', ['sass', 'saas', 's a a s', 'software as a service'], { cue: W('product products platform startup subscription cloud b2b'), win: 5 });
    E('UI/UX', ['u i u x', 'ui ux', 'ui slash ux', 'u i slash u x', 'you i you x', 'ui and ux', 'u i and u x']);
    E('HTML', ['h t m l', 'html', 'h t ml', 'hatch t m l', 'edge t m l', 'h team l']);
    E('CSS', ['c s s', 'css', 'cee ess ess', 'see s s']);
    E('XML', ['x m l', 'xml', 'ex em el']);
    E('HTTP', ['h t t p', 'http', 'hatch t t p']);
    E('HTTPS', ['h t t p s', 'https']);
    E('JVM', ['j v m']);
    E('DSA', ['d s a', 'dsa', 'dee ess ay'], { cue: W('data structures algorithms leetcode coding placement dsa'), win: 6 });
    E('LeetCode', ['leet code', 'leetcode'], null);
    E('LeetCode', ['lead code', 'late code', 'lit code', 'lete code'], { cue: W('dsa problems problem practice solved solving questions hackerrank codechef codeforces competitive daily streak rating contest platform'), win: 6 });
    E('HackerRank', ['hacker rank', 'hackerrank', 'hacker ranked']);
    E('CodeChef', ['code chef', 'codechef', 'code shef']);
    E('Codeforces', ['code forces', 'codeforces', 'code force']);
    E('GeeksforGeeks', ['geeks for geeks', 'geek for geeks', 'geeksforgeeks', 'geeks 4 geeks']);
  
    // — AI / ML —
    E('ChatGPT', ['chat g p t', 'chat gpt', 'chat jpt', 'chat gp t', 'chat gbt', 'chat jbt', 'chat g b t', 'chat jeepeetee', 'chat jee pee tee', 'chatgpt', 'chat gpd', 'chat gp d', 'chat chip t', 'chat jpg']);
    E('GPT', ['g p t', 'gpt', 'jpt', 'jpg four'], { cue: W('openai model chat llm four 4 3 5 turbo'), win: 4 });
    E('OpenAI', ['open a i', 'open ai', 'open eye', 'openai', 'open ay i']);
    E('Gemini', ['gemini', 'jemini', 'gem in i', 'jim ni', 'gemini.'], { cue: W('google chatgpt claude llm ai model models gpt'), win: 6 });
    E('Copilot', ['co pilot', 'copilot', 'cop pilot', 'co-pilot']);
    E('Perplexity', ['perplexity', 'per plexity', 'perplexity ai']);
    E('DeepSeek', ['deep seek', 'deepseek', 'deep sick', 'deep seak']);
    E('Llama', ['llama', 'lama', 'lamma'], { cue: W('meta model llm ollama open source local'), win: 5 });
    E('Ollama', ['ollama', 'o llama', 'oh llama', 'ollamma']);
    E('LLM', ['l l m', 'llm', 'el el em', 'ell ell em', 'l lm', 'll m']);
    E('LLMs', ['l l ms', 'llms', 'l l ems']);
    E('NLP', ['n l p', 'nlp', 'en el pee']);
    E('RAG', ['rag'], { cue: W('retrieval augmented generation llm vector embeddings embedding chunks langchain pipeline'), win: 6 });
    E('RAG', ['r a g', 'are a g', 'r ag']);
    E('GenAI', ['gen ai', 'gen a i', 'generative a i', 'genai', 'jen ai']);
    E('Generative AI', ['generative a i', 'generative ai']);
    E('AI', ['a i', 'ay eye', 'ai'], null);
    E('ML', ['m l', 'em el', 'ml'], { cue: W('machine learning model models ai data science deep training'), win: 4 });
    E('CNN', ['c n n', 'cnn', 'see en en']);
    E('RNN', ['r n n', 'rnn', 'are n n']);
    E('LSTM', ['l s t m', 'lstm', 'el ess tee em']);
    E('GAN', ['gan'], { cue: W('generative adversarial network networks discriminator generator'), win: 6 });
    E('YOLO', ['yolo', 'yo lo'], { cue: W('object detection model opencv computer vision v5 v8 yolov5 yolov8 bounding boxes'), win: 6 });
    E('Transformers', ['transformers'], { cue: W('bert attention hugging face nlp model models llm'), win: 6 });
    E('BERT', ['bert', 'burt'], { cue: W('nlp transformer transformers hugging face model models embeddings'), win: 5 });
    E('embeddings', ['embedding', 'embeddings'], null);
    E('vector database', ['vector data base', 'vector db', 'vector d b'], null);
    E('Pinecone', ['pine cone', 'pinecone', 'pine coin'], { cue: W('vector database embeddings rag'), win: 6 });
    E('ChromaDB', ['chroma db', 'chroma d b', 'chromadb', 'chrome a db'], { cue: W('vector database embeddings rag'), win: 6 });
    E('FAISS', ['f a i s s', 'faiss', 'fice', 'fais'], { cue: W('vector index similarity search embeddings rag facebook'), win: 5 });
    E('prompt engineering', ['prompt engineering'], null);
  
    // — web / mobile misc —
    E('React Native', ['react native', 'reactive native', 'react naitive', 'react nated']);
    E('Android Studio', ['android studio', 'android studios']);
    E('Next.js', ['next dot js', 'next dot j s']);
    E('Node.js', ['node dot js', 'node dot j s']);
    E('npm', ['n p m', 'npm', 'en pee em']);
    E('Maven', ['maven', 'mayven', 'mavin', 'maiven'], { cue: W('java build pom dependency dependencies spring gradle'), win: 6 });
    E('Gradle', ['gradle', 'grade le', 'gray dle', 'grad le'], { cue: W('java android build maven kotlin'), win: 6 });
    E('Postgres', ['postgres', 'post grass', 'post gress']);
    E('SEO', ['s e o', 'seo', 'ess ee oh']);
    E('CMS', ['c m s', 'cms', 'see em ess']);
    E('WordPress', ['word press', 'wordpress', 'word pressed']);
    E('Shopify', ['shop if i', 'shopify', 'shop a fy', 'shop ify']);
    E('Razorpay', ['razor pay', 'razorpay', 'raser pay', 'razor pe']);
    E('Stripe', ['stripe'], { cue: W('payment payments gateway razorpay checkout subscription billing'), win: 5 });
    E('UPI', ['u p i', 'upi', 'you pee eye', 'u pi']);
    E('OTP', ['o t p', 'otp', 'oh tee pee']);
    E('KYC', ['k y c', 'kyc', 'kay why see']);
    E('IoT', ['i o t', 'iot', 'eye oh tee', 'i o teee', 'internet of things']);
    E('Arduino', ['arduino', 'are dweeno', 'ardu eno', 'our dweeno', 'ardhino', 'arduinos', 'are do we no']);
    E('Raspberry Pi', ['raspberry pie', 'raspberry pi', 'rasp berry pi', 'raspberry p i']);
    E('Blockchain', ['block chain', 'blockchain', 'black chain']);
    E('Solidity', ['solidity', 'solid ity']);
    E('Web3', ['web 3', 'web three', 'wave 3', 'wave three', 'web3']);
    E('Agile', ['agile', 'a gile', 'a jile'], { cue: W('scrum sprint sprints methodology kanban jira standup stand-up'), win: 6 });
    E('Scrum', ['scrum', 'scram', 'scrum master'], { cue: W('agile sprint sprints master standup jira kanban'), win: 5 });
    E('Kanban', ['kanban', 'can ban', 'can bun', 'kan ban']);
    E('KPI', ['k p i', 'kpi', 'kay pee eye']);
    E('KPIs', ['k p is', 'k p i s', 'kpis']);
    E('ROI', ['r o i', 'roi', 'are oh eye']);
    E('CRM', ['c r m', 'crm', 'see are em']);
    E('ERP', ['e r p', 'erp', 'ee are pee']);
    E('SAP', ['s a p', 'sap'], { cue: W('erp hana abap module modules fico mm sd consultant'), win: 6 });
    E('Salesforce', ['sales force', 'salesforce']);
    E('B2B', ['b two b', 'b 2 b', 'b to b', 'b2b', 'bee two bee']);
    E('B2C', ['b two c', 'b 2 c', 'b to c', 'b2c']);
  
    // — Indian exam / govt terms (UPSC / SSC / banking / defence tracks) —
    E('UPSC', ['u p s c', 'upsc', 'you pee es see', 'u p s see', 'up sc'], { cue: W('civil services ias exam prelims mains interview ips ifs'), win: 6 });
    E('UPSC', ['u p s c', 'you pee es see', 'u p s see']);
    E('SSC', ['s s c', 'ssc', 'ess ess see']);
    E('SSC CGL', ['s s c c g l', 'ssc cgl', 'ssc c g l', 's s c cgl']);
    E('IBPS', ['i b p s', 'ibps', 'eye bee pee ess']);
    E('SBI', ['s b i', 'sbi', 'ess bee eye']);
    E('RBI', ['r b i', 'rbi', 'are bee eye']);
    E('SEBI', ['sebi', 'say be', 'se bi', 's e b i', 'sebby']);
    E('NABARD', ['nabard', 'na bard', 'nab hard', 'n a b a r d']);
    E('NITI Aayog', ['niti aayog', 'nithi aayog', 'neeti aayog', 'niti ayog', 'nitti aayog']);
    E('MGNREGA', ['mgnrega', 'm g n r e g a', 'manrega', 'mnrega', 'nrega']);
    E('GST', ['g s t', 'gst', 'jee ess tee']);
    E('IAS', ['i a s', 'ias', 'eye ay ess'], { cue: W('civil services upsc officer exam collector district'), win: 6 });
    E('IPS', ['i p s', 'ips', 'eye pee ess'], { cue: W('civil services upsc officer police exam'), win: 6 });
    E('NDA', ['n d a', 'nda'], { cue: W('defence army navy air force exam cadet ssb khadakwasla'), win: 6 });
    E('SSB', ['s s b', 'ssb', 'ess ess bee'], { cue: W('interview defence army navy air force nda cds afcat'), win: 6 });
    E('Aadhaar', ['aadhaar', 'adhar', 'aadhar', 'adhaar', 'adhaar card'], { cue: W('card number uidai linked linking pan identity biometric'), win: 5 });
    E('Lok Sabha', ['lok sabha', 'lock sabha', 'lok saba', 'look sabha']);
    E('Rajya Sabha', ['rajya sabha', 'raj ya sabha', 'rajiya sabha', 'rajya saba']);
    E('Panchayati Raj', ['panchayati raj', 'panchayat raj', 'pan chayati raj']);
  
    // ─────────────────── Devanagari → Latin terms ───────────────────
    // hi-IN recognition often writes English tech words phonetically in
    // Hindi script. Map the common ones straight back.
    const DEV_ALIASES = {
      'GitHub': ['गिटहब', 'गिट हब', 'गिथब', 'गिट-हब', 'गिटहब'],
      'Power BI': ['पावर बीआई', 'पावर बी आई', 'पावर बी.आई', 'पावर बिज़', 'पावर बी'],
      'Python': ['पायथन', 'पाइथन', 'पाईथन', 'पाइथोन', 'पायथॉन'],
      'Java': ['जावा'],
      'JavaScript': ['जावास्क्रिप्ट', 'जावा स्क्रिप्ट', 'जावास्क्रिप्ट'],
      'SQL': ['एसक्यूएल', 'एस क्यू एल', 'सीक्वल', 'एसक्युएल'],
      'MySQL': ['माइ एसक्यूएल', 'माय एसक्यूएल', 'मायएसक्यूएल'],
      'API': ['एपीआई', 'ए पी आई'],
      'React': ['रिएक्ट', 'रीएक्ट'],
      'Node.js': ['नोड जेएस', 'नोडजेएस', 'नोड.जेएस'],
      'Docker': ['डॉकर', 'डोकर'],
      'Kubernetes': ['कुबेरनेट्स', 'कुबरनेट्स', 'कुबेर्नेट्स'],
      'AWS': ['एडब्ल्यूएस', 'ए डब्ल्यू एस', 'एडब्लूएस'],
      'Excel': ['एक्सेल'],
      'HTML': ['एचटीएमएल', 'एच टी एम एल'],
      'CSS': ['सीएसएस', 'सी एस एस'],
      'Machine Learning': ['मशीन लर्निंग'],
      'Data Science': ['डेटा साइंस', 'डाटा साइंस'],
      'ChatGPT': ['चैट जीपीटी', 'चैटजीपीटी', 'चैट जी पी टी'],
      'Flutter': ['फ्लटर', 'फ्लटर'],
      'Android': ['एंड्रॉइड', 'एंड्रायड', 'एण्ड्रॉइड'],
      'backend': ['बैकएंड', 'बैक एंड', 'बैकएण्ड'],
      'frontend': ['फ्रंटएंड', 'फ्रंट एंड', 'फ्रंटएण्ड'],
      'web development': ['वेब डेवलपमेंट', 'वेब डिवेलपमेंट'],
      'UPSC': ['यूपीएससी', 'यू पी एस सी'],
      'SSC': ['एसएससी'],
      'RBI': ['आरबीआई']
    };
  
    // ───────────────────────── phonetic skeleton ─────────────────────────
    // Vowel-insensitive consonant skeleton with confusable pairs merged.
    function skel(word) {
      let s = String(word).toLowerCase().replace(/[^a-z0-9]/g, '');
      if (!s) return '';
      s = s.replace(/ph/g, 'f').replace(/ck/g, 'k').replace(/kn/g, 'n').replace(/wr/g, 'r')
        .replace(/qu/g, 'kw').replace(/x/g, 'ks').replace(/c(?=[eiy])/g, 's')
        .replace(/sh/g, 'S').replace(/ch/g, 'j').replace(/th/g, 't').replace(/dh/g, 'd')
        .replace(/gh/g, 'g').replace(/bh/g, 'b').replace(/kh/g, 'k');
      let out = '';
      for (const ch of s) {
        if ('aeiouyhw'.indexOf(ch) !== -1) continue;
        let c = ch;
        if (c === 'p') c = 'b';
        else if (c === 't') c = 'd';
        else if (c === 'k' || c === 'c' || c === 'q') c = 'g';
        else if (c === 'z') c = 's';
        else if (c === 'v') c = 'f';
        if (out[out.length - 1] !== c) out += c;
      }
      return out;
    }
  
    function lev(a, b) {
      if (a === b) return 0;
      const m = a.length, n = b.length;
      if (!m) return n; if (!n) return m;
      let prev = new Array(n + 1);
      for (let j = 0; j <= n; j++) prev[j] = j;
      for (let i = 1; i <= m; i++) {
        const cur = [i];
        for (let j = 1; j <= n; j++) {
          cur[j] = Math.min(prev[j] + 1, cur[j - 1] + 1, prev[j - 1] + (a[i - 1] === b[j - 1] ? 0 : 1));
        }
        prev = cur;
      }
      return prev[n];
    }
  
    // Devanagari → rough Latin (just good enough for skeleton matching)
    const DEV_CONS = {
      'क': 'k', 'ख': 'kh', 'ग': 'g', 'घ': 'gh', 'ङ': 'n', 'च': 'ch', 'छ': 'chh', 'ज': 'j', 'झ': 'jh', 'ञ': 'n',
      'ट': 't', 'ठ': 'th', 'ड': 'd', 'ढ': 'dh', 'ण': 'n', 'त': 't', 'थ': 'th', 'द': 'd', 'ध': 'dh', 'न': 'n',
      'प': 'p', 'फ': 'f', 'ब': 'b', 'भ': 'bh', 'म': 'm', 'य': 'y', 'र': 'r', 'ल': 'l', 'व': 'v', 'श': 'sh',
      'ष': 'sh', 'स': 's', 'ह': 'h', 'ळ': 'l', 'क़': 'k', 'ख़': 'kh', 'ग़': 'g', 'ज़': 'z', 'ड़': 'd', 'ढ़': 'dh', 'फ़': 'f'
    };
    const DEV_VOWEL = {
      'अ': 'a', 'आ': 'aa', 'इ': 'i', 'ई': 'ee', 'उ': 'u', 'ऊ': 'oo', 'ऋ': 'ri', 'ए': 'e', 'ऐ': 'ai', 'ओ': 'o', 'औ': 'au', 'ऑ': 'o'
    };
    const DEV_MATRA = {
      'ा': 'aa', 'ि': 'i', 'ी': 'ee', 'ु': 'u', 'ू': 'oo', 'ृ': 'ri', 'े': 'e', 'ै': 'ai', 'ो': 'o', 'ौ': 'au', 'ॉ': 'o', 'ॅ': 'e'
    };
    function devToLatin(s) {
      let out = '';
      const chars = Array.from(s);
      for (let i = 0; i < chars.length; i++) {
        const ch = chars[i];
        if (DEV_CONS[ch]) {
          out += DEV_CONS[ch];
          const nx = chars[i + 1];
          if (nx === '़') { i++; }
          const nn = chars[i + 1];
          if (nn === '्') { i++; continue; }                 // virama: no inherent vowel
          if (nn && DEV_MATRA[nn]) continue;                 // matra supplies the vowel
          out += 'a';                                        // inherent 'a'
        } else if (DEV_VOWEL[ch]) out += DEV_VOWEL[ch];
        else if (DEV_MATRA[ch]) out += DEV_MATRA[ch];
        else if (ch === 'ं' || ch === 'ँ') out += 'n';
        else if (/[A-Za-z0-9]/.test(ch)) out += ch;
      }
      return out;
    }
    const HAS_DEV = /[\u0900-\u097F]/;
  
    // ───────────────────────── tokenising ─────────────────────────
    function tokenize(text) {
      const toks = [];
      const re = /\S+/g;
      let m, last = 0;
      while ((m = re.exec(text))) {
        const raw = m[0];
        const parts = raw.match(/^([^A-Za-z0-9\u0900-\u097F]*)([\s\S]*?)([^A-Za-z0-9\u0900-\u097F]*)$/);
        const body = parts[2];
        toks.push({
          space: text.slice(last, m.index),
          lead: parts[1], body: body, trail: parts[3],
          core: body.toLowerCase().replace(/['’]/g, '').replace(/[-–—]/g, ' ')
        });
        last = m.index + raw.length;
      }
      return { toks, tail: text.slice(last) };
    }
    function rebuild(toks, tail) {
      let out = '';
      for (const t of toks) out += t.space + t.lead + t.body + t.trail;
      return out + tail;
    }
  
    // ───────────────────────── session vocabulary ─────────────────────────
    const S = {
      lower: new Set(),          // every word the candidate's own documents contain (lowercase)
      vocab: [],                 // [{display, lower, sk}] distinctive terms from the documents
      bigrams: new Map(),        // 'second' -> [{first, display}]
      ready: false
    };
  
    const LEX_VOCAB = [];        // canonical terms of the built-in lexicon, for fuzzy matching
    const DEV_MAP = new Map();   // devanagari alias -> Latin canonical
    const ALIAS_MAP = new Map(); // 'get her' -> [entry, ...]
    let MAX_ALIAS_N = 1;
  
    (function buildStatic() {
      for (const e of ENTRIES) {
        for (const a of e.aliases) {
          const key = a.replace(/[-–—]/g, ' ').replace(/\s+/g, ' ').trim();
          if (!ALIAS_MAP.has(key)) ALIAS_MAP.set(key, []);
          ALIAS_MAP.get(key).push(e);
          MAX_ALIAS_N = Math.max(MAX_ALIAS_N, key.split(' ').length);
        }
      }
      const seen = new Set();
      for (const e of ENTRIES) {
        const c = e.canon;
        const lc = c.toLowerCase();
        if (seen.has(lc)) continue;
        seen.add(lc);
        const sk = skel(c);
        if (sk.length >= 6 && !COMMON.has(lc)) LEX_VOCAB.push({ display: c, lower: lc, sk });
      }
      for (const canon of Object.keys(DEV_ALIASES)) {
        for (const a of DEV_ALIASES[canon]) DEV_MAP.set(a, canon);
      }
    })();
  
    // Canonical spellings worth restoring when the engine lower-cases them
    // ("github" -> "GitHub", "mysql" -> "MySQL", "html" -> "HTML").
    const CASE_MAP = new Map();
    (function buildCase() {
      for (const e of ENTRIES) {
        const c = e.canon;
        if (/\s/.test(c)) continue;
        const lc = c.toLowerCase();
        if (c === lc) continue;                       // already plain lowercase
        if (COMMON.has(lc)) continue;                 // 'excel', 'swift', 'node'... leave as spoken
        if (!(/[A-Z].*[A-Z]/.test(c) || /\d/.test(c) || /[a-z][A-Z]/.test(c) || /^[A-Z]{2,}$/.test(c) || c === 'GitHub')) continue;
        CASE_MAP.set(lc, c);
      }
    })();
  
    function isDistinctive(raw) {
      // CamelCase, ALLCAPS (2+), digits, dots/plus/hash, or a Capitalised word
      return /[a-z][A-Z]/.test(raw) || /^[A-Z]{2,}[a-z]?$/.test(raw) || /\d/.test(raw) ||
        /[.+#]/.test(raw.replace(/^[.+#]+|[.+#]+$/g, '')) || /^[A-Z][a-z]{3,}/.test(raw);
    }
  
    function ingestDocument(text) {
      if (!text) return;
      const clean = String(text).replace(/[\u2022\u25CF\u25AA•·|]/g, ' ').slice(0, 20000);
      const { toks } = tokenize(clean);
      let prevCore = '', prevDisplay = '';
      for (const t of toks) {
        const body = t.body;
        if (!body) { prevCore = ''; continue; }
        const lc = body.toLowerCase();
        if (!HAS_DEV.test(body)) {
          S.lower.add(lc.replace(/['’]/g, ''));
          if (body.length >= 3 && !FUNCTION_WORDS.has(lc) && !COMMON.has(lc) && isDistinctive(body)) {
            const sk = skel(body);
            if (sk.length >= 4 && !S.vocab.some(v => v.lower === lc)) S.vocab.push({ display: body, lower: lc, sk });
          }
          // bigram memory: "vibe coding" lets us repair "wife coding"
          if (prevCore && !FUNCTION_WORDS.has(prevCore) && prevCore.length >= 3 && lc.length >= 3 && !FUNCTION_WORDS.has(lc)) {
            const arr = S.bigrams.get(lc) || [];
            if (!arr.some(x => x.first === prevCore)) arr.push({ first: prevCore, display: prevDisplay });
            S.bigrams.set(lc, arr);
          }
          prevCore = lc.replace(/[^a-z0-9.+#]/g, '');
          prevDisplay = body;
        } else prevCore = '';
      }
    }
  
    function configure(opts) {
      opts = opts || {};
      S.lower = new Set(); S.vocab = []; S.bigrams = new Map();
      (opts.texts || []).forEach(ingestDocument);
      S.lang = opts.lang || 'english';
      S.ready = true;
      return { vocabSize: S.vocab.length };
    }
  
    // ───────────────────────── gating ─────────────────────────
    function hasAny(windowCores, list) {
      if (!list || !list.length) return false;
      const joined = ' ' + windowCores.join(' ') + ' ';
      for (const w of list) {
        if (w.indexOf(' ') === -1) { if (windowCores.indexOf(w) !== -1) return true; }
        else if (joined.indexOf(' ' + w + ' ') !== -1) return true;
      }
      return false;
    }
  
    function gateOK(entry, toks, i, n) {
      const g = entry.gate;
      if (!g) return true;
      const win = g.win || 6;
      const prev = i > 0 ? toks[i - 1].core : '';
      const next = i + n < toks.length ? toks[i + n].core : '';
      const before = toks.slice(Math.max(0, i - win), i).map(t => t.core);
      const after = toks.slice(i + n, i + n + win).map(t => t.core);
      const around = before.concat(after);
  
      if (g.nextOnly) return g.nextOnly.indexOf(next) !== -1;
      if (g.next && g.next.indexOf(next) !== -1) return true;
      if (g.anti && hasAny(around, g.anti)) return false;
      if (g.rejectNext && g.rejectNext.indexOf(next) !== -1) return false;
      if (g.both) return g.prev.indexOf(prev) !== -1 && hasAny(around, g.cue);
  
      const cueHit = !!(g.cue && hasAny(around, g.cue));
      if (cueHit) return true;                                   // a strong topical cue beats the prev-word veto
      if (g.prevNot && g.prevNot.indexOf(prev) !== -1) return false;
  
      const needsPositive = !!(g.cue || g.prev);
      if (!needsPositive) return true;
      if (g.prev && g.prev.indexOf(prev) !== -1) return true;
      // the candidate's own resume/JD uses this tool -> they probably said it
      if (!g.noSession && S.ready && S.lower.has(entry.canon.toLowerCase().replace(/[^a-z0-9.+# ]/g, ''))) return true;
      return false;
    }
  
    // ───────────────────────── spelled-out acronyms ─────────────────────────
    const ACR_MAP = new Map();
    W(`API APIs SQL HTML CSS AWS GCP OOP UI UX JWT LLM LLMs NLP ML AI GPT REST JSON XML HTTP HTTPS SDK IDE ETL BI
      SaaS CRM ERP DSA SDE QA UAT SEO GST RBI SEBI UPSC SSC IBPS CGL SBI IAS IPS PDF CSV DAX ORM MVC MVP CLI GUI DOM
      TCP IP DNS VPN SSH SSL TLS OTP KYC CNN RNN GAN RAG GPU CPU RAM SSD KPI ROI OKR UPI JVM CDS SSB HR IoT`)
      .forEach(a => ACR_MAP.set(a.toLowerCase(), a));
    ACR_MAP.set('cicd', 'CI/CD');
    ACR_MAP.set('uiux', 'UI/UX');
    ACR_MAP.set('kpis', 'KPIs');
    ACR_MAP.set('sscc', null); ACR_MAP.delete('sscc');
  
    // "a p i" / "s q l" / "c i c d": a run of single letters that spells a known acronym
    function joinSpelledLetters(toks) {
      const single = (t) => t && /^[a-z]$/.test(t.core) && !t.lead && !t.trail.replace(/\./g, '');
      const out = [];
      let i = 0;
      while (i < toks.length) {
        if (single(toks[i])) {
          let run = 0;
          while (i + run < toks.length && run < 6 && single(toks[i + run])) run++;
          let best = 0, letters = '';
          for (let L = 2; L <= run; L++) {
            const cand = toks.slice(i, i + L).map(t => t.core).join('');
            if (ACR_MAP.has(cand)) { best = L; letters = cand; }
          }
          if (best >= 2) {
            const first = toks[i], last = toks[i + best - 1];
            const canon = ACR_MAP.get(letters);
            out.push({ space: first.space, lead: '', body: canon, trail: last.trail, core: canon.toLowerCase(), changed: true });
            i += best; continue;
          }
        }
        out.push(toks[i]); i++;
      }
      return out;
    }
  
    // ───────────────────────── core correction ─────────────────────────
    function trySession(toks, i, stats) {
      // returns {n, text} or null — fuzzy snap to the candidate's own vocabulary / lexicon
      const maxN = Math.min(3, toks.length - i);
      for (let n = maxN; n >= 1; n--) {
        const span = toks.slice(i, i + n);
        if (span.some(t => !t.body || HAS_DEV.test(t.body))) continue;
        const parts = span.map(t => t.core.replace(/[^a-z0-9]/g, ''));
        if (parts.some(p => !p)) continue;
        const heard = parts.join('');
        if (heard.length < 4) continue;
        // never rewrite plain English single words on fuzzy evidence
        if (n === 1 && (COMMON.has(parts[0]) || FUNCTION_WORDS.has(parts[0]))) continue;
        if (n >= 2 && parts.every(p => COMMON.has(p) || FUNCTION_WORDS.has(p))) {
          // all-common multiword spans ("get her", "is position") only via exact skeleton equality to session vocab
        }
        const hsk = skel(heard);
        if (hsk.length < 4) continue;
  
        // 1) the candidate's own documents (most trusted)
        for (const v of S.vocab) {
          if (v.lower === heard) continue;
          const d = lev(hsk, v.sk);
          const ok = d === 0 || (d === 1 && v.sk.length >= 7 && hsk.length >= 6);
          if (!ok) continue;
          // multiword spans must be genuinely uncommon unless skeleton is identical
          if (n >= 2 && d > 0) continue;
          if (n >= 2 && parts.every(p => COMMON.has(p) || FUNCTION_WORDS.has(p)) && v.sk.length < 5) continue;
          return { n, text: v.display };
        }
        // 2) built-in lexicon (exact skeleton only, skeleton ≥ 6)
        if (n >= 2 || !COMMON.has(parts[0])) {
          for (const v of LEX_VOCAB) {
            if (v.lower.replace(/[^a-z0-9]/g, '') === heard) continue;
            if (lev(hsk, v.sk) === 0) {
              if (n >= 2 && parts.every(p => COMMON.has(p) || FUNCTION_WORDS.has(p))) continue;
              return { n, text: v.display };
            }
          }
        }
      }
      return null;
    }
  
    function tryBigram(toks, i) {
      // "wife coding" -> "vibe coding" when the resume contains "vibe coding"
      const t = toks[i], nx = toks[i + 1];
      if (!t || !nx || !t.body || !nx.body) return null;
      const a = t.core.replace(/[^a-z0-9]/g, '');
      const b = nx.core.replace(/[^a-z0-9]/g, '');
      if (a.length < 2 || FUNCTION_WORDS.has(a) || COMMON.has(a) || FUNCTION_WORDS.has(b) || b.length < 3) return null;
      const cands = S.bigrams.get(b);
      if (!cands) return null;
      const ask = skel(a);
      for (const c of cands) {
        if (c.first === a) return null;                     // already right
        const ckk = skel(c.first);
        if (ckk.length < 2) continue;
        if (lev(ask, ckk) <= 1 && Math.abs(a.length - c.first.length) <= 3) {
          return { text: c.display };
        }
      }
      return null;
    }
  
    function tryAlias(toks, i) {
      const maxN = Math.min(MAX_ALIAS_N, toks.length - i);
      for (let n = maxN; n >= 1; n--) {
        const span = toks.slice(i, i + n);
        if (span.some(x => !x.body)) continue;
        // punctuation inside a phrase ("get, her") means it isn't one phrase
        if (n > 1 && span.slice(0, -1).some(x => x.trail)) continue;
        const key = span.map(x => x.core).join(' ').replace(/\s+/g, ' ');
        const entries = ALIAS_MAP.get(key);
        if (!entries) continue;
        for (const e of entries) {
          if (!gateOK(e, toks, i, n)) continue;
          const heard = span.map(x => x.body).join(' ');
          return { n, canon: e.canon, changed: heard !== e.canon };
        }
      }
      return null;
    }
  
    function correct(text, opts) {
      if (!text || typeof text !== 'string') return text;
      const stats = { fixes: 0 };
      let { toks, tail } = tokenize(text);
      if (!toks.length) return text;
  
      toks = joinSpelledLetters(toks);
      const out = [];
      let i = 0;
      while (i < toks.length) {
        const t = toks[i];
  
        // Devanagari tech words -> Latin
        if (HAS_DEV.test(t.body)) {
          let done = false;
          for (let n = Math.min(3, toks.length - i); n >= 1 && !done; n--) {
            const span = toks.slice(i, i + n);
            if (span.some(x => !x.body)) continue;
            const key = span.map(x => x.body).join(' ');
            const keyNoSp = span.map(x => x.body).join('');
            const hit = DEV_MAP.get(key) || DEV_MAP.get(keyNoSp);
            if (hit) {
              out.push({ space: t.space, lead: t.lead, body: hit, trail: span[span.length - 1].trail, core: hit.toLowerCase() });
              i += n; stats.fixes++; done = true;
            }
          }
          if (done) continue;
          // generic transliteration → skeleton match (len ≥ 4 only; Hindi words are short & ambiguous)
          const sk = skel(devToLatin(t.body));
          if (sk.length >= 4) {
            let match = null;
            for (const v of S.vocab) if (lev(sk, v.sk) === 0) { match = v.display; break; }
            if (!match) for (const v of LEX_VOCAB) if (lev(sk, v.sk) === 0) { match = v.display; break; }
            if (match) { out.push({ space: t.space, lead: t.lead, body: match, trail: t.trail, core: match.toLowerCase() }); i++; stats.fixes++; continue; }
          }
          out.push(t); i++; continue;
        }
  
        // 1) alias table (longest phrase first)
        const al = tryAlias(toks, i);
        if (al) {
          out.push({ space: t.space, lead: toks[i].lead, body: al.canon, trail: toks[i + al.n - 1].trail, core: al.canon.toLowerCase() });
          if (al.changed) stats.fixes++;
          i += al.n; continue;
        }
  
        // 2) bigram repair from resume
        if (S.ready) {
          const bg = tryBigram(toks, i);
          if (bg) { out.push({ space: t.space, lead: t.lead, body: bg.text, trail: t.trail, core: bg.text.toLowerCase() }); i++; stats.fixes++; continue; }
        }
        // 3) fuzzy snap to session vocab / lexicon
        const fz = trySession(toks, i, stats);
        if (fz) {
          const span = toks.slice(i, i + fz.n);
          out.push({ space: t.space, lead: span[0].lead, body: fz.text, trail: span[fz.n - 1].trail, core: fz.text.toLowerCase() });
          i += fz.n; stats.fixes++; continue;
        }
        // 4) casing restore (github -> GitHub, html -> HTML)
        const cased = CASE_MAP.get(t.core);
        if (cased && t.body !== cased) {
          out.push({ space: t.space, lead: t.lead, body: cased, trail: t.trail, core: t.core }); i++; continue;
        }
        out.push(t); i++;
      }
  
      const result = rebuild(out, tail);
      if (opts && opts.stats) return { text: result, fixes: stats.fixes };
      return result;
    }
  
    // How well does a raw alternative fit the candidate's world?
    // Used to choose between the engine's n-best alternatives.
    function scoreAlternative(text) {
      if (!text) return 0;
      const { toks } = tokenize(text);
      let exact = 0;
      for (const t of toks) {
        const c = t.core.replace(/[^a-z0-9.+# ]/g, '');
        if (!c || FUNCTION_WORDS.has(c)) continue;
        if (CASE_MAP.has(c) || ALIAS_MAP.has(c) && ALIAS_MAP.get(c).some(e => e.canon.toLowerCase() === c)) exact++;
        else if (S.vocab.some(v => v.lower === c)) exact++;
      }
      const r = correct(text, { stats: true });
      return exact + 0.6 * r.fixes;
    }
  
    root.SttFix = { correct, configure, scoreAlternative, _skel: skel, _devToLatin: devToLatin, _state: S };
    if (typeof module !== 'undefined' && module.exports) module.exports = root.SttFix;
  })(typeof window !== 'undefined' ? window : globalThis);