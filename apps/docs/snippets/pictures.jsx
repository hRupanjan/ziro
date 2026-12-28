{/* The pictures of the guide pages, in the home page's language: a dot is an agent,
    a ring is a boundary, a line is something moving, lime is Ziro at work.
    Colours and motion live in style.css (.pic). Text is at least 20 units on a
    640 wide canvas, so it stays readable on a phone. */}

export const MachinePicture = () => (
  <svg className="pic" viewBox="0 0 640 336" role="img" aria-label="Ziro runs inside your machine, next to your files, shell and memory. Lines go out from it to the model you choose, to MCP servers and to the web.">
    <rect className="wall" x="8" y="26" width="380" height="302" rx="6" />
    <text className="mute" x="28" y="58">your machine</text>
    <path className="wire" d="M150,120L210,162M150,190H196M150,258L212,214" />
    <path className="go" pathLength="1" d="M288,170L452,82" />
    <path className="go" pathLength="1" d="M294,190H452" />
    <path className="go" pathLength="1" d="M288,210L452,298" />
    <circle className="hoop" cx="244" cy="190" r="46" />
    <path className="lime" d="M24,28L76,28L76,39L46,61L76,61L76,72L24,72L24,61L54,39L24,39Z" transform="translate(209 155) scale(.7)" />
    <text x="140" y="124" textAnchor="end">files</text>
    <text x="140" y="197" textAnchor="end">shell</text>
    <text x="140" y="270" textAnchor="end">memory</text>
    <text x="468" y="85">any model</text>
    <text x="468" y="197">MCP servers</text>
    <text x="468" y="309">the web</text>
  </svg>
);

export const StepsPicture = () => (
  <svg className="pic" viewBox="0 0 640 170" role="img" aria-label="Three steps: install Ziro, add one API key, ask your first question.">
    <path className="go" pathLength="1" d="M150,62H274" />
    <path className="go go-2" pathLength="1" d="M366,62H490" />
    <circle className="hoop" cx="104" cy="62" r="44" />
    <path className="ink" d="M84,66V84H124V66M104,36V62M94,53L104,63L114,53" />
    <circle className="hoop" cx="320" cy="62" r="44" />
    <circle className="ink" cx="306" cy="62" r="12" /><path className="ink" d="M318,62H346M338,62V73" />
    <circle className="hoop" cx="536" cy="62" r="44" />
    <path className="ink" d="M514,46L530,62L514,78" /><circle className="lime" cx="551" cy="62" r="9" />
    <text x="104" y="148" textAnchor="middle">install</text>
    <text x="320" y="148" textAnchor="middle">add a key</text>
    <text x="536" y="148" textAnchor="middle">ask</text>
  </svg>
);

export const GatePicture = () => (
  <svg className="pic" viewBox="0 0 640 300" role="img" aria-label="A command from the agent meets a gate with three ways through. Allow: it runs. Ask: it waits for you, then runs. Deny: it stops at the gate.">
    <circle className="lime" cx="26" cy="150" r="14" />
    <path className="wire" d="M46,150H70" />
    <rect className="chip" x="70" y="126" width="130" height="48" rx="6" />
    <text x="135" y="157" textAnchor="middle">npm test</text>
    <path className="wire" d="M200,150H282M216,150C250,150 236,54 282,54M216,150C250,150 236,246 282,246" />
    <path className="wall-line" d="M296,8V34M296,74V130M296,170V292" />
    <path className="go" pathLength="1" d="M282,54H494" />
    <path className="go go-3" pathLength="1" d="M282,150H494" />
    <circle className="hoop" cx="426" cy="150" r="20" />
    <path className="ink" d="M420,141V159M432,141V159" />
    <path className="stop" d="M284,230V262" />
    <text className="big" x="336" y="42">allow</text>
    <text className="big" x="336" y="138">ask</text>
    <text className="big" x="336" y="254">deny</text>
    <text x="508" y="61">it runs</text>
    <text x="508" y="157">you decide</text>
    <text x="508" y="254">it stops</text>
  </svg>
);

export const PluginPicture = () => (
  <svg className="pic" viewBox="0 0 640 176" role="img" aria-label="Four stages of a plugin. Install: it is on your machine. Inert: its code does not run. Trust: you say yes. Live: its code runs.">
    <path className="go" pathLength="1" d="M132,64H192" />
    <path className="go go-2" pathLength="1" d="M292,64H352" />
    <path className="go go-3" pathLength="1" d="M452,64H512" />
    <path className="hoop" d="M46.6,31.3A46,46 0 1 0 113.4,31.3" /><path className="ink" d="M80,6V40M69,30L80,41L91,30" /><rect className="ink" x="66" y="52" width="28" height="28" />
    <circle className="hoop" cx="240" cy="64" r="46" /><rect className="ink off" x="226" y="50" width="28" height="28" />
    <path className="hoop" d="M433.4,31.3A46,46 0 1 0 433.4,96.7M433.4,31.3L462,14" /><path className="ink" d="M382,65L395,78L419,50" />
    <circle className="hoop" cx="560" cy="64" r="46" /><rect className="lime" x="544" y="48" width="32" height="32" />
    <text x="80" y="154" textAnchor="middle">install</text>
    <text x="240" y="154" textAnchor="middle">inert</text>
    <text x="400" y="154" textAnchor="middle">you trust it</text>
    <text x="560" y="154" textAnchor="middle">live</text>
  </svg>
);

export const TurnPicture = () => (
  <svg className="pic" viewBox="0 0 640 330" role="img" aria-label="One turn. Your message passes the input guard, gets its context and reaches the agent. The agent calls tools through the permission gate and reads the results, as often as it needs. Then the reply passes the output guard and reaches you.">
    <path className="ink" d="M20,74V98" />
    <path className="go" pathLength="1" d="M20,86H276" />
    <path className="wall-line" d="M88,54V76M88,96V118" />
    <circle className="hoop" cx="170" cy="86" r="12" />
    <circle className="lime" cx="320" cy="86" r="34" />
    <path className="loop" pathLength="1" d="M352,108C404,146 404,194 358,228" />
    <path className="loop loop-2" pathLength="1" d="M282,230C236,194 236,146 288,108" />
    <path className="ink" d="M375,227L357,229L360,211M271,111L289,107L288,125" />
    <path className="wall-line" d="M362,168H380M402,168H420" />
    <rect className="chip" x="266" y="236" width="108" height="48" rx="6" />
    <text x="320" y="267" textAnchor="middle">tools</text>
    <path className="go go-3" pathLength="1" d="M364,86H612" />
    <path className="wall-line" d="M530,54V76M530,96V118" />
    <path className="ink" d="M612,74V98" />
    <text x="4" y="36">message</text>
    <text className="mute" x="88" y="148" textAnchor="middle">guard</text>
    <text className="mute" x="170" y="148" textAnchor="middle">context</text>
    <text x="320" y="36" textAnchor="middle">agent</text>
    <text className="mute" x="430" y="175">permission gate</text>
    <text className="mute" x="530" y="148" textAnchor="middle">guard</text>
    <text x="636" y="36" textAnchor="end">reply</text>
  </svg>
);

export const AgentPicture = () => (
  <svg className="pic" viewBox="0 0 640 268" role="img" aria-label="One folder with a persona, a model, tools, permissions and memory settings becomes one agent you can talk to.">
    <rect className="wall" x="8" y="8" width="300" height="250" rx="6" />
    <text className="mute" x="28" y="42">agents/coder/</text>
    <path className="ink" d="M28,75H46M28,111H46M28,147H46M28,183H46M28,219H46" />
    <text x="62" y="82">persona</text>
    <text x="62" y="118">model</text>
    <text x="62" y="154">tools</text>
    <text x="62" y="190">permissions</text>
    <text x="62" y="226">memory</text>
    <path className="go" pathLength="1" d="M308,133H462" />
    <circle className="lime" cx="504" cy="133" r="34" />
    <text x="504" y="204" textAnchor="middle">one agent</text>
  </svg>
);

export const FlavourPicture = () => (
  <svg className="pic" viewBox="0 0 640 272" role="img" aria-label="The research flavour is one room with three agents: researcher, analyst and writer. All three share one memory.">
    <rect className="wall" x="8" y="8" width="624" height="256" rx="6" />
    <text className="mute" x="28" y="42">research</text>
    <path className="go" pathLength="1" d="M120,126C120,176 160,212 212,212" />
    <path className="go" pathLength="1" d="M320,126V188" />
    <path className="go" pathLength="1" d="M520,126C520,176 480,212 428,212" />
    <circle className="lime" cx="120" cy="108" r="16" />
    <circle className="lime" cx="320" cy="108" r="16" />
    <circle className="lime" cx="520" cy="108" r="16" />
    <text x="120" y="80" textAnchor="middle">researcher</text>
    <text x="320" y="80" textAnchor="middle">analyst</text>
    <text x="520" y="80" textAnchor="middle">writer</text>
    <rect className="chip" x="212" y="188" width="216" height="48" rx="6" />
    <text x="320" y="219" textAnchor="middle">shared memory</text>
  </svg>
);

export const MemoryPicture = () => (
  <svg className="pic" viewBox="0 0 640 292" role="img" aria-label="Four memories, one inside the other. User: facts about you, in every project. Project: facts about the code. Agent: what it learned here. Scratchpad: this thread only.">
    <rect className="wall" x="8" y="8" width="624" height="276" rx="6" />
    <rect className="wall" x="34" y="56" width="572" height="206" rx="6" />
    <rect className="wall" x="60" y="104" width="520" height="136" rx="6" />
    <rect className="chip" x="86" y="156" width="468" height="60" rx="6" />
    <text x="28" y="40">user</text><text className="mute" x="612" y="40" textAnchor="end">about you, in every project</text>
    <text x="54" y="88">project</text><text className="mute" x="586" y="88" textAnchor="end">about this code</text>
    <text x="80" y="136">agent</text><text className="mute" x="560" y="136" textAnchor="end">what it learned here</text>
    <circle className="lime" cx="112" cy="186" r="11" />
    <text x="136" y="193">scratchpad</text><text className="mute" x="536" y="193" textAnchor="end">this thread</text>
  </svg>
);

export const CompactionPicture = () => (
  <svg className="pic" viewBox="0 0 640 262" role="img" aria-label="Ten messages in a row. The seven older ones are folded into one short summary. The three newest stay word for word.">
    <text x="20" y="30">older messages</text>
    <text x="620" y="30" textAnchor="end">newest</text>
    <path className="ink" d="M20,48h32v40h-32zM76,48h32v40h-32zM132,48h32v40h-32zM188,48h32v40h-32zM244,48h32v40h-32zM300,48h32v40h-32zM356,48h32v40h-32z" />
    <path className="ink" d="M468,48h32v40h-32zM528,48h32v40h-32zM588,48h32v40h-32z" />
    <path className="wire" d="M20,100L170,178M388,100V178" />
    <path className="go" pathLength="1" d="M484,100V176" />
    <path className="go" pathLength="1" d="M544,100V176" />
    <path className="go" pathLength="1" d="M604,100V176" />
    <rect className="chip" x="170" y="178" width="218" height="48" rx="6" />
    <text x="279" y="209" textAnchor="middle">short summary</text>
    <path className="ink" d="M468,182h32v40h-32zM528,182h32v40h-32zM588,182h32v40h-32z" />
    <text className="mute" x="620" y="254" textAnchor="end">word for word</text>
  </svg>
);

export const ToolsPicture = () => (
  <svg className="pic" viewBox="0 0 640 296" role="img" aria-label="A few core tools are always connected to the agent: read_file, grep, save_memory. All other tools wait on a shelf. The agent searches the shelf and connects one, here web_fetch, when it needs it.">
    <circle className="lime" cx="36" cy="160" r="26" />
    <path className="wire" d="M60,150L130,76M62,156L130,136M62,166L130,196" />
    <rect className="chip" x="130" y="52" width="164" height="44" rx="6" />
    <rect className="chip" x="130" y="112" width="164" height="44" rx="6" />
    <rect className="chip" x="130" y="172" width="164" height="44" rx="6" />
    <text x="212" y="81" textAnchor="middle">read_file</text>
    <text x="212" y="141" textAnchor="middle">grep</text>
    <text x="212" y="201" textAnchor="middle">save_memory</text>
    <text className="mute" x="130" y="34">always there</text>
    <rect className="wall" x="410" y="52" width="222" height="224" rx="6" />
    <text className="mute" x="410" y="34">on the shelf</text>
    <path className="ink off" d="M434,76h28v28h-28zM482,76h28v28h-28zM530,76h28v28h-28zM578,76h28v28h-28zM434,124h28v28h-28zM482,124h28v28h-28zM530,124h28v28h-28zM578,124h28v28h-28zM434,172h28v28h-28zM482,172h28v28h-28zM530,172h28v28h-28zM578,172h28v28h-28z" />
    <path className="go go-2" pathLength="1" d="M424,254H294" />
    <path className="go go-3" pathLength="1" d="M130,254C90,254 66,226 52,184" />
    <rect className="chip" x="130" y="232" width="164" height="44" rx="6" />
    <text x="212" y="261" textAnchor="middle">web_fetch</text>
    <text className="mute" x="436" y="261">loaded</text>
  </svg>
);

export const SubagentPicture = () => (
  <svg className="pic" viewBox="0 0 640 250" role="img" aria-label="The agent hands a task to a subagent in its own closed space. The subagent reads many files there. Only one short result comes back.">
    <circle className="lime" cx="44" cy="124" r="30" />
    <path className="go" pathLength="1" d="M84,104H392" />
    <path className="go go-3" pathLength="1" d="M392,146H84" />
    <text x="238" y="88" textAnchor="middle">one task</text>
    <text x="238" y="180" textAnchor="middle">one short result</text>
    <circle className="hoop" cx="510" cy="124" r="116" />
    <circle className="lime" cx="510" cy="124" r="17" />
    <path className="wire" d="M498,108L464,72M510,102V58M522,108L556,72M530,124H578M522,140L556,176M510,146V190M498,140L464,176" />
    <path className="ink" d="M444,50h18v22h-18zM501,34h18v22h-18zM558,50h18v22h-18zM580,113h18v22h-18zM558,176h18v22h-18zM501,192h18v22h-18zM444,176h18v22h-18z" />
    <text x="44" y="190" textAnchor="middle">agent</text>
  </svg>
);

export const LayersPicture = () => (
  <svg className="pic" viewBox="0 0 640 268" role="img" aria-label="Three layers of settings. This project's settings lie on top, but only when you trust the folder. Your own settings come next. The settings shipped with Ziro are at the bottom. The agent gets the topmost value for each key.">
    <rect className="wall" x="8" y="8" width="410" height="68" rx="6" />
    <rect className="chip" x="8" y="96" width="410" height="68" rx="6" />
    <rect className="chip" x="8" y="184" width="410" height="68" rx="6" />
    <text x="28" y="49">this project</text><text className="mute" x="398" y="49" textAnchor="end">if you trust it</text>
    <text x="28" y="137">your settings</text><text className="mute" x="398" y="137" textAnchor="end">~/.ziro</text>
    <text x="28" y="225">shipped with Ziro</text>
    <path className="wall-line" d="M452,20V64" />
    <path className="go go-3" pathLength="1" d="M418,42C500,42 540,70 556,102" />
    <path className="go go-2" pathLength="1" d="M418,130H540" />
    <path className="go" pathLength="1" d="M418,218C500,218 540,190 556,158" />
    <circle className="lime" cx="574" cy="130" r="26" />
    <text x="574" y="196" textAnchor="middle">agent</text>
  </svg>
);

export const TiersPicture = () => (
  <svg className="pic" viewBox="0 0 640 250" role="img" aria-label="An agent names a tier, not a model. Planning gets the provider's strongest model, execution its everyday model, fast execution its small one.">
    <text x="8" y="67">planning</text>
    <text x="8" y="142">execution</text>
    <text x="8" y="217">fast execution</text>
    <path className="go" pathLength="1" d="M178,60H392" />
    <path className="go go-2" pathLength="1" d="M178,135H392" />
    <path className="go go-3" pathLength="1" d="M178,210H392" />
    <rect className="wall" x="392" y="8" width="240" height="234" rx="6" />
    <path className="ink" d="M412,38h44v44h-44zM418,119h32v32h-32zM424,200h20v20h-20z" />
    <text x="474" y="67">strongest</text>
    <text x="474" y="142">everyday</text>
    <text x="474" y="217">small</text>
  </svg>
);

export const SandboxPicture = () => (
  <svg className="pic" viewBox="0 0 640 262" role="img" aria-label="A command inside the sandbox. It can read and write your project. Writes to the rest of your machine and the network are stopped at the sandbox wall.">
    <rect className="wall" x="8" y="8" width="430" height="246" rx="6" />
    <text className="mute" x="28" y="42">sandbox</text>
    <rect className="chip" x="28" y="106" width="130" height="48" rx="6" />
    <text x="93" y="137" textAnchor="middle">npm test</text>
    <path className="go" pathLength="1" d="M158,130H262" />
    <path className="ink" d="M266,112H284L290,119H314V150H266Z" />
    <text x="290" y="184" textAnchor="middle">your project</text>
    <path className="wire" d="M93,106C93,66 160,62 424,62M93,154C93,216 160,220 424,220" />
    <path className="stop" d="M426,46V78M426,204V236" />
    <text x="458" y="69">the network</text>
    <text x="458" y="227">other folders</text>
  </svg>
);

export const McpPicture = () => (
  <svg className="pic" viewBox="0 0 640 262" role="img" aria-label="The agent reaches three MCP servers through the permission gate. Each server brings its own tools.">
    <circle className="lime" cx="44" cy="130" r="30" />
    <path className="wire" d="M80,118C150,118 170,46 240,46M84,130H240M80,142C150,142 170,214 240,214" />
    <path className="wall-line" d="M256,8V34M256,58V118M256,142V202M256,226V254" />
    <path className="go" pathLength="1" d="M240,46H350" />
    <path className="go go-2" pathLength="1" d="M240,130H350" />
    <path className="go go-3" pathLength="1" d="M240,214H350" />
    <rect className="chip" x="350" y="18" width="282" height="56" rx="6" />
    <rect className="chip" x="350" y="102" width="282" height="56" rx="6" />
    <rect className="chip" x="350" y="186" width="282" height="56" rx="6" />
    <text x="370" y="53">github</text>
    <text x="370" y="137">browser</text>
    <text x="370" y="221">your own</text>
    <path className="ink" d="M504,37h18v18h-18zM536,37h18v18h-18zM568,37h18v18h-18zM504,121h18v18h-18zM536,121h18v18h-18zM504,205h18v18h-18z" />
    <text x="44" y="194" textAnchor="middle">agent</text>
  </svg>
);

export const QueuePicture = () => (
  <svg className="pic" viewBox="0 0 640 220" role="img" aria-label="Jobs wait in a line. Two workers take one each. The results are stored, so you can fetch them later.">
    <text className="mute" x="8" y="22">waiting</text>
    <text className="mute" x="318" y="22" textAnchor="middle">workers</text>
    <text className="mute" x="632" y="22" textAnchor="end">stored results</text>
    <path className="ink" d="M8,92h36v36h-36zM64,92h36v36h-36zM120,92h36v36h-36z" />
    <path className="go" pathLength="1" d="M168,104C220,104 230,70 276,70" />
    <path className="go go-2" pathLength="1" d="M168,116C220,116 230,160 276,160" />
    <circle className="hoop" cx="318" cy="70" r="34" /><circle className="lime" cx="318" cy="70" r="13" />
    <circle className="hoop" cx="318" cy="160" r="34" /><circle className="lime" cx="318" cy="160" r="13" />
    <path className="go go-3" pathLength="1" d="M360,70C420,70 430,104 496,104" />
    <path className="go go-3" pathLength="1" d="M360,160C420,160 430,122 496,122" />
    <rect className="wall" x="496" y="60" width="136" height="106" rx="6" />
    <path className="ink" d="M516,92H612M516,113H612M516,134H580" />
  </svg>
);

export const HomesPicture = () => (
  <svg className="pic" viewBox="0 0 640 250" role="img" aria-label="Two places. Your home folder, in .ziro, holds your keys, your settings, your chats and your memory. A project's .ziro folder holds settings for that project, and counts only when you trust it.">
    <rect className="wall" x="8" y="8" width="300" height="234" rx="6" />
    <rect className="wall" x="332" y="8" width="300" height="234" rx="6" />
    <text className="mute" x="28" y="42">~/.ziro</text>
    <text className="mute" x="352" y="42">project/.ziro</text>
    <path className="ink" d="M28,81H46M28,121H46M28,161H46M28,201H46M352,81H370" />
    <text x="62" y="88">your keys</text>
    <text x="62" y="128">your settings</text>
    <text x="62" y="168">your chats</text>
    <text x="62" y="208">your memory</text>
    <text x="386" y="88">project settings</text>
    <text className="mute" x="352" y="208">used once you trust it</text>
  </svg>
);
