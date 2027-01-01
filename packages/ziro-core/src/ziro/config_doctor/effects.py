"""What Ziro does at runtime about each kind of problem. Derived from the
loaders as of 2026-10-16 (see the spec's effect table); keep in step with them."""
from __future__ import annotations

IGNORED = "Ignored."
DEFAULT_USED = "Ignored; the default is used."
READ_AS_FALSE = "Read as false."
FAILS = "This agent's config fails to load."
PLUGINS_OFF = "Plugins are disabled for this agent."
MODES_OFF = "Execution modes are disabled for this agent."
SERVER_UNUSED = "This server is not used."
PLUGINS_UNCHECKED = "Installed plugins' MCP servers were not checked."
MCP_INHERITS_ENV = "The server gets every environment variable, API keys included."
MCP_MINIMAL_ENV = "The server starts with the OS basics only; a token it read from the environment is not passed."
FILE_IGNORED = "File ignored."
AGENT_YAML = (
    "meta and persona use lower layers or defaults, plugins are disabled, "
    "and every other section of this agent fails to load."
)
LAYER_YAML = "Host settings (resources, security, skills, MCP catalog, data location) fail to load."
RESOURCES_FAIL = "Ziro fails when it reads this resource setting."
REGISTRY_DEFAULT = "Ignored; the default agent is 'default'."
REGISTRY_FALLBACK = "The first enabled agent is used instead."
FLAVOUR_YAML = "The flavour loads with defaults."
FLAVOUR_AGENT = "Not shown in this flavour."
OVERLAY_IGNORED = "Overlay ignored."
OVERLAY_VALUE = "Ignored; the agent's own value applies."
UNTRUSTED = "Ignored until this project is trusted."
DATA_PROJECT = ("Ignored; only your own ~/.ziro/settings.yaml or the ZIRO_DATA_LOCATION env var "
                "can say where chats are saved.")
DATA_LOCATION = "Chats are saved in your home folder (~/.ziro/projects)."
SCRATCH_FALLBACK = "Each session uses its own temporary private folder for tmp:// files."


def narrow_only(layer: str | None) -> str:
    """A narrow-only key's effect, naming the lower layer that sets it
    (``None``: only the built-in default does)."""
    source = {"user": "user's", None: "default"}.get(layer, layer)
    return f"Can only tighten the {source} value until this project is trusted."


SHADOWED = "Not read: settings.yaml in the same folder defines this section."
THEME_SKIPPED = "Theme skipped."
SECRET_PLAINTEXT = "Still used, but stored in plaintext."
SECRETS_UNREADABLE = "Every key in this secret source reads as unset."
KEY_OVERRIDDEN = "Requests go to the account of the login stored in ziro."
PROVIDERS_UNREAD = "No custom provider loads."
PROVIDER_SKIPPED = "This provider does not load."
PROVIDER_ADDRESS = "Ziro uses the address in the file."
THEME_COLOUR = "The built-in Ziro colour is used for this slot."
DUPLICATE = "The earlier value is ignored."
MODELS_YAML = "File ignored; tiers and capability overrides come from env and defaults."
TOOLS_OFF_TIER = "Routes to this tier are refused."
LITERAL_MODEL = "Runs on this model; literal ids are deprecated, map a tier in models.yaml."
RESPONSE_FORMAT = "Spawns of this subagent are refused until the schema is fixed."

SANDBOX_UNAVAILABLE = "Every run_shell call in sandbox mode fails closed; the command does not run."
SANDBOX_BACKEND = "run_shell runs inside this backend."
SANDBOX_NEWER = "Runs; this backend version is newer than the one tested."

LEGACY_IMAGE_CAP = "Read as max_bytes.image; move it there."

# Sections whose loaders drop an invalid value instead of raising.
_LENIENT = frozenset({"meta", "persona", "tools", "mcp"})


def section_effect(section: str, inner: tuple[str | int, ...], *, unknown_key: bool) -> str:
    """Effect of a problem in an agent section. ``inner`` is the location inside it."""
    if section == "plugins":
        return PLUGINS_OFF  # strict, unknown keys rejected: the gate fails closed
    if section == "attachments" and inner == ("max_image_bytes",):
        return LEGACY_IMAGE_CAP  # pre-@ key load_attachment_config still honours
    if section == "permissions" and inner[:1] == ("commands",):
        return FAILS  # strict: a misspelled rule must not leave a command unguarded
    if unknown_key:
        return IGNORED
    if section == "meta" and inner[:1] == ("retry",):
        return FAILS  # load_retry_config still raises
    if section in _LENIENT:
        return DEFAULT_USED
    if section == "modes":
        return MODES_OFF
    return FAILS


def split_yaml_effect(section: str) -> str:
    if section == "persona":
        return "Ignored; lower layers or defaults are used."
    if section == "plugins":
        return PLUGINS_OFF
    return FAILS


def layer_effect(section: str, *, unknown_key: bool) -> str:
    if unknown_key:
        return IGNORED
    return RESOURCES_FAIL if section == "resources" else DEFAULT_USED
