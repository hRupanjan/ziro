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
