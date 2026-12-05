#!/bin/sh
# Adventure Party for OpenCode installer — renders each role's model into the
# agent/command files, symlinks the party into a config dir and manages the
# AGENTS.md fragment block. Idempotent. Two layouts:
#
#   ./install.sh               install / refresh the layout the marker names
#   ./install.sh --split       split layout: the party lives in its own config
#                              dir, the plain dir stays raw, the opencode-ap
#                              wrapper is installed, and the party service
#                              gets a port pin of its own
#   ./install.sh --always-on   flat layout: the party rides the plain config
#                              dir (today's behaviour)
#   ./install.sh --no-check    same, without checking models against OpenCode
#   ./install.sh --uninstall   remove the layout the marker names
#
# Layout stickiness: --split writes "layout: split" and --always-on
# "layout: flat" into <target>/.adventure-party; a bare run refreshes
# whichever layout the marker names (no marker ⇒ flat, today's fresh
# install). A forgotten flag must never re-pollute the plain config.
# --uninstall removes the marked layout; the plain dir stays plain either way.
#
# Env seams (the tests run against temp dirs; the defaults are the real
# layout):
#   OPENCODE_CONFIG_DIR       the flat layout's target and, in the split
#                             layout, the party's own config dir
#                             (defaults: $HOME/.config/opencode,
#                             $HOME/.config-ap/opencode)
#   OPENCODE_BASE_CONFIG_DIR  the plain config dir the split layout symlinks
#                             into and keeps raw (default: $HOME/.config/opencode)
#   OPENCODE_BIN_DIR          where the opencode-ap wrapper lands
#                             (default: $HOME/.local/bin)
#
# Agents and commands are linked from .generated/, where tools/party_models.py
# stamps the models from party-models.jsonc (+ party-models.local.jsonc) into
# copies of agents/*.md and commands/*.md. Skills are linked directly. After
# editing a models file or an agent/command source, run ./install.sh again;
# OpenCode only picks up edited files after `opencode service restart`.
set -eu

REPO=$(cd "$(dirname "$0")" && pwd)
# The plain config dir: the flat layout installs here; the split layout keeps
# it raw and symlinks the shared files (opencode.jsonc, plugins/, node_modules/)
# into it, so models, permissions and MCP config stay one copy.
BASE="${OPENCODE_BASE_CONFIG_DIR:-$HOME/.config/opencode}"
# The split layout's party config dir. OPENCODE_CONFIG_DIR also remains the
# flat layout's target override — today's seam.
DEST="${OPENCODE_CONFIG_DIR:-$HOME/.config-ap/opencode}"
FLAT="${OPENCODE_CONFIG_DIR:-$BASE}"
BIN="${OPENCODE_BIN_DIR:-$HOME/.local/bin}"
MARKER=".adventure-party"
MARK_BEGIN="<!-- BEGIN adventure-party (opencode-ap)"
MARK_END="<!-- END adventure-party (opencode-ap) -->"

link() {
  # link <src> <dest-dir>  — -n so an existing symlink-to-dir is replaced, not followed
  ln -sfn "$1" "$2/$(basename "$1")"
  echo "linked $2/$(basename "$1")"
}

unlink_link() {
  # unlink_link <path> — remove <path> only when it is a symlink; a real file
  # there is the user's, and stays. The if/fi (not `[ -L ] && unlink`) is
  # deliberate: the && form returns 1 when the test fails, and under set -e
  # that would abort the caller — every call site relies on exit 0.
  if [ -L "$1" ]; then
    unlink "$1"
    echo "unlinked ${1##*/}"
  fi
}

strip_fragment() {
  # strip_fragment <path> — remove the marker block from <path>, in place.
  python3 - "$1" "$MARK_BEGIN" "$MARK_END" <<'PYEOF'
import sys
path, begin, end = sys.argv[1], sys.argv[2], sys.argv[3]
try:
    text = open(path, encoding="utf-8").read()
except FileNotFoundError:
    sys.exit(0)
if begin not in text:
    sys.exit(0)
head, _, rest = text.partition(begin)
_, tail_marker, tail = rest.partition(end)
open(path, "w", encoding="utf-8").write(head.rstrip("\n") + ("\n" + tail.lstrip("\n") if tail.strip() else "\n"))
print("fragment removed from", path)
PYEOF
}

render_agents() {
  # render_agents — $DEST/AGENTS.md = strip_fragment($BASE/AGENTS.md) + the
  # repo's fragment, as a real generated file (like .generated/), refreshed on
  # every run. The markers stay inside the fragment so the block is legible,
  # strippable on re-runs, and removable by --uninstall.
  python3 - "$DEST/AGENTS.md" "$BASE/AGENTS.md" "$REPO/AGENTS.fragment.md" \
      "$MARK_BEGIN" "$MARK_END" <<'PYEOF'
import sys
out, base_path, frag_path, begin, end = sys.argv[1:6]
fragment = open(frag_path, encoding="utf-8").read().strip()
try:
    base = open(base_path, encoding="utf-8").read()
except FileNotFoundError:
    base = ""
if begin in base:
    head, _, rest = base.partition(begin)
    _, _, tail = rest.partition(end)
    base = head.rstrip("\n") + ("\n" + tail.lstrip("\n") if tail.strip() else "\n")
base = base.rstrip("\n")
with open(out, "w", encoding="utf-8") as f:
    f.write((base + "\n\n" if base else "") + fragment + "\n")
print("fragment rendered into", out)
PYEOF
}

pin_split_service_port() {
  # Pin an explicit service port in $DEST/service.json. Both variants derive
  # the port from the shared data dir's runtime registration, so left alone
  # the plain and AP services collide on one port (found in the field
  # 2026-12-05). The config dir's service.json is the per-variant pin;
  # opencode merges its password in beside it at service start. An existing
  # pin is kept as-is: a re-run must not move a running service.
  python3 - "$DEST/service.json" <<'PYEOF'
import json, os, socket, sys

path = sys.argv[1]

def free(port):
    s = socket.socket()
    try:
        s.bind(("127.0.0.1", port))
        return True
    except OSError:
        return False
    finally:
        s.close()

data = {}
if os.path.exists(path):
    try:
        with open(path, encoding="utf-8") as f:
            data = json.load(f)
    except (OSError, ValueError):
        data = {}
if isinstance(data.get("port"), int):
    sys.exit(0)
port = next((p for p in range(49400, 49901) if free(p)), None)
if port is None:
    sys.exit("no free port in 49400-49900")
data["port"] = port
with open(path, "w", encoding="utf-8") as f:
    json.dump(data, f, indent=2)
    f.write("\n")
print("service port pinned:", port)
PYEOF
}

detect_layout() {
  # Which layout does the marker name? The split marker is checked first:
  # after a --split, a bare run (a forgotten flag) must never re-pollute the
  # plain config dir. No marker anywhere ⇒ flat, today's fresh install.
  for d in "$DEST" "$FLAT"; do
    if [ -f "$d/$MARKER" ]; then
      case "$(cat "$d/$MARKER")" in
        *"layout: split"*) LAYOUT=split; return 0 ;;
        *"layout: flat"*)  LAYOUT=flat;  return 0 ;;
      esac
    fi
  done
  LAYOUT=flat
}

party_links() {
  # party_links <dir> — link the rendered agents and commands and the skills.
  # Iterate the sources, link their rendered copies: a stale file left in
  # .generated/ by a removed or renamed role is never linked.
  mkdir -p "$1/agents" "$1/commands" "$1/skills"
  for f in "$REPO"/agents/*.md;   do link "$REPO/.generated/agents/${f##*/}" "$1/agents";   done
  for f in "$REPO"/commands/*.md; do link "$REPO/.generated/commands/${f##*/}" "$1/commands"; done
  for s in "$REPO"/skills/*/;     do link "${s%/}" "$1/skills"; done
}

unparty_links() {
  # unparty_links <dir> — the inverse of party_links: only symlinks go.
  for f in fighter cleric wizard; do
    unlink_link "$1/agents/$f.md"
  done
  for f in plan party long-rest; do
    unlink_link "$1/commands/$f.md"
  done
  for s in party-run session-zero; do
    unlink_link "$1/skills/$s"
  done
}

install_flat() {
  party_links "$FLAT"

  # AGENTS.md: replace our marker block (or append it) with the repo's fragment.
  strip_fragment "$FLAT/AGENTS.md"
  python3 - "$FLAT/AGENTS.md" "$REPO/AGENTS.fragment.md" <<'PYEOF'
import sys
dest, frag_path = sys.argv[1], sys.argv[2]
fragment = open(frag_path, encoding="utf-8").read().strip()
try:
    existing = open(dest, encoding="utf-8").read().rstrip("\n")
except FileNotFoundError:
    existing = ""
out = (existing + "\n\n" if existing else "") + fragment + "\n"
open(dest, "w", encoding="utf-8").write(out)
print("fragment installed into", dest)
PYEOF

  # Stickiness: refreshes of a flat install stay flat.
  printf 'layout: flat\n' > "$FLAT/$MARKER"
  # An explicit switch away from split: drop the split marker so the next bare
  # run refreshes flat, not split.
  if [ "$FLAT" != "$DEST" ] && [ -f "$DEST/$MARKER" ]; then
    unlink "$DEST/$MARKER"
    echo "removed stale split marker from $DEST"
  fi
}

install_split() {
  mkdir -p "$DEST"  # the shared symlinks below need the dir to exist

  # The shared files are symlinks into the plain dir — one opencode.jsonc, one
  # plugins/ and node_modules/. The latter two only when the plain dir has
  # them: a stock machine has no node_modules, and a dangling link would be a
  # lie. opencode.jsonc is linked even when absent, so the wrapper's missing-
  # config check fires with the right message.
  if [ ! -e "$BASE/opencode.jsonc" ]; then
    echo "install.sh: warning: $BASE/opencode.jsonc is missing — opencode-ap will error until it exists" >&2
  fi
  link "$BASE/opencode.jsonc" "$DEST"
  for n in plugins node_modules; do
    [ -d "$BASE/$n" ] && link "$BASE/$n" "$DEST"
  done

  party_links "$DEST"
  render_agents

  # Stickiness: the marker names the layout, so a bare re-run refreshes split.
  printf 'layout: split\n' > "$DEST/$MARKER"
  if [ "$FLAT" != "$DEST" ] && [ -f "$FLAT/$MARKER" ]; then
    unlink "$FLAT/$MARKER"
    echo "removed stale flat marker from $FLAT"
  fi

  # The wrapper that points opencode at the split config dir.
  mkdir -p "$BIN"
  link "$REPO/tools/opencode-ap" "$BIN"

  # The service-port pin (see pin_split_service_port). A failure warns but
  # does not abort: everything else about the install is sound, and the
  # message says how to fix the port by hand.
  if ! pin_split_service_port; then
    echo "install.sh: warning: could not pin an opencode-ap service port;" >&2
    echo "  the AP service may collide with the plain one — fix it with" >&2
    echo "  'opencode-ap service set port <N>'" >&2
  fi

  # The cutover: the plain dir stays raw.
  unparty_links "$BASE"
  strip_fragment "$BASE/AGENTS.md"
}

UNINSTALL=0
SPLIT=0
ALWAYS_ON=0
CHECK=""
for arg in "$@"; do
  case "$arg" in
    --uninstall) UNINSTALL=1 ;;
    --no-check)  CHECK="--no-check" ;;
    --split)     SPLIT=1 ;;
    --always-on) ALWAYS_ON=1 ;;
    *) echo "usage: $0 [--no-check | --uninstall | --split | --always-on]" >&2; exit 2 ;;
  esac
done
if [ "$SPLIT" = 1 ] && [ "$ALWAYS_ON" = 1 ]; then
  echo "usage: --split and --always-on are opposites; pick one" >&2
  exit 2
fi

if [ "$UNINSTALL" = 1 ]; then
  # Remove the layout the marker names; the plain dir stays plain either way.
  detect_layout
  if [ "$LAYOUT" = split ]; then
    unparty_links "$DEST"
    for n in opencode.jsonc plugins node_modules; do
      unlink_link "$DEST/$n"
    done
    strip_fragment "$DEST/AGENTS.md"
    [ -f "$DEST/$MARKER" ] && unlink "$DEST/$MARKER"
    # The port pin belongs to the variant that is going away.
    [ -f "$DEST/service.json" ] && unlink "$DEST/service.json"
    unlink_link "$BIN/opencode-ap"
  else
    unparty_links "$FLAT"
    strip_fragment "$FLAT/AGENTS.md"
    [ -f "$FLAT/$MARKER" ] && unlink "$FLAT/$MARKER"
  fi
  echo "uninstalled (files in $REPO untouched)"
  exit 0
fi

# Render first: if a model doesn't resolve, stop before touching any config.
# ($CHECK is unquoted on purpose: empty means no argument.)
if ! python3 "$REPO/tools/party_models.py" $CHECK; then
  echo "install.sh: models not rendered; nothing was installed." >&2
  exit 1
fi

if [ "$SPLIT" = 1 ]; then
  LAYOUT=split
elif [ "$ALWAYS_ON" = 1 ]; then
  LAYOUT=flat
else
  detect_layout
fi

if [ "$LAYOUT" = split ]; then
  install_split
  echo
  echo "Done. The party variant is \`opencode-ap\` (wrapper in $BIN); plain"
  echo "\`opencode\` stays raw. If the party edition is already running,"
  echo "\`opencode-ap service restart\` loads changed models."
else
  install_flat
  echo
  echo "Done. Verify in OpenCode: /agents should list fighter, cleric, wizard;"
  echo "/plan, /party, /long-rest should be offered. If OpenCode is already"
  echo "running, \`opencode service restart\` loads changed models."
fi
