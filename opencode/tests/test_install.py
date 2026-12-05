"""Tests for install.sh — run: python3 -m unittest discover tests

Each test installs a temp copy of the repo into a temp OPENCODE_CONFIG_DIR,
with PARTY_MODEL_CATALOG pointing at a fake catalog, so nothing touches the
real ~/.config/opencode or asks a running OpenCode. The split-layout tests
add OPENCODE_BASE_CONFIG_DIR and OPENCODE_BIN_DIR, so every path the
installer writes is a temp dir — no real home, no `opencode` binary needed.
"""

import json
import os
import shutil
import subprocess
import tempfile
import unittest

from test_party_models import REPO, SHIPPED, catalog_json, frontmatter_model

import party_models

COPY = ["install.sh", "AGENTS.fragment.md", party_models.MASTER, "tools", "agents",
        "commands", "skills"]

FRAGMENT_PATH = os.path.join(REPO, "AGENTS.fragment.md")


def read_text(path):
    with open(path, encoding="utf-8") as f:
        return f.read()


def fragment_text():
    """The repo's fragment, stripped — install.sh appends it with one \\n."""
    return read_text(FRAGMENT_PATH).strip()


class InstallTests(unittest.TestCase):

    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="party-install-test-")
        self.addCleanup(shutil.rmtree, self.tmp)
        self.root = os.path.join(self.tmp, "repo")
        os.makedirs(self.root)
        for name in COPY:
            src = os.path.join(REPO, name)
            if os.path.isdir(src):
                shutil.copytree(src, os.path.join(self.root, name),
                                ignore=shutil.ignore_patterns("__pycache__"))
            else:
                shutil.copy2(src, self.root)
        self.dest = os.path.join(self.tmp, "config")
        self.catalog = os.path.join(self.tmp, "catalog.json")
        with open(self.catalog, "w", encoding="utf-8") as f:
            f.write(catalog_json())

    def install(self, *args):
        # Both seams point at the temp dir so the flat target is a temp dir
        # even if the flat layout ever resolves to BASE instead of the
        # OPENCODE_CONFIG_DIR override — the real home is never a fallback.
        env = dict(os.environ, OPENCODE_CONFIG_DIR=self.dest,
                   OPENCODE_BASE_CONFIG_DIR=self.dest,
                   **{party_models.CATALOG_ENV: self.catalog})
        p = subprocess.run(["sh", os.path.join(self.root, "install.sh")] + list(args),
                           env=env, cwd=self.tmp, capture_output=True, text=True)
        return p.returncode, p.stdout, p.stderr

    def write_local(self, text):
        with open(os.path.join(self.root, party_models.LOCAL), "w", encoding="utf-8") as f:
            f.write(text)

    def assert_dest_untouched(self):
        self.assertFalse(os.path.exists(self.dest),
                         "install.sh must stop before creating anything in the config dir")

    def test_links_generated_files_with_shipped_models(self):
        code, out, err = self.install()
        self.assertEqual(code, 0, err)
        for rel, value in SHIPPED.items():
            link = os.path.join(self.dest, rel)
            self.assertTrue(os.path.islink(link), rel)
            self.assertEqual(os.readlink(link),
                             os.path.join(self.root, party_models.OUT_DIR, rel),
                             "%s must link the rendered copy, not the source" % rel)
            self.assertEqual(frontmatter_model(link), ["model: " + value], rel)
        for skill in ("party-run", "session-zero"):
            self.assertEqual(os.readlink(os.path.join(self.dest, "skills", skill)),
                             os.path.join(self.root, "skills", skill))
        with open(os.path.join(self.dest, "AGENTS.md"), encoding="utf-8") as f:
            self.assertIn("BEGIN adventure-party", f.read())

    def test_local_override_reaches_the_installed_file(self):
        self.write_local('{ "fighter": { "model": "local/qwen-flash-next", "effort": "deep" } }')
        code, out, err = self.install()
        self.assertEqual(code, 0, err)
        self.assertEqual(frontmatter_model(os.path.join(self.dest, "agents/fighter.md")),
                         ["model: local/qwen-flash-next#deep"])

    def test_bad_model_aborts_before_installing(self):
        self.write_local('{ "fighter": { "model": "openrouter/qwen/qwen3.8-flash", "effort": "deep" } }')
        code, out, err = self.install()
        self.assertEqual(code, 1, out + err)
        self.assertIn("fighter: model openrouter/qwen/qwen3.8-flash has no effort 'deep'", err)
        self.assertIn("nothing was installed", err)
        self.assert_dest_untouched()

    def test_bad_model_keeps_an_existing_install(self):
        code, _, err = self.install()
        self.assertEqual(code, 0, err)
        self.write_local('{ "cleric": { "model": "nope/nope" } }')
        code, out, err = self.install()
        self.assertEqual(code, 1, out + err)
        self.assertEqual(frontmatter_model(os.path.join(self.dest, "agents/cleric.md")),
                         ["model: " + SHIPPED["agents/cleric.md"]])

    def test_no_check_is_passed_to_the_renderer(self):
        self.write_local('{ "cleric": { "model": "nope/nope", "effort": "whatever" } }')
        code, out, err = self.install("--no-check")
        self.assertEqual(code, 0, err)
        self.assertEqual(frontmatter_model(os.path.join(self.dest, "agents/cleric.md")),
                         ["model: nope/nope#whatever"])

    def test_unknown_argument_installs_nothing(self):
        code, out, err = self.install("--nocheck")
        self.assertEqual(code, 2, out + err)
        self.assertIn("usage:", err)
        self.assert_dest_untouched()
        self.assertFalse(os.path.exists(os.path.join(self.root, party_models.OUT_DIR)))

    def test_reinstall_repoints_links_from_the_sources(self):
        # Installs before the models file linked agents/*.md and commands/*.md
        # straight from the repo; a re-run must move them to .generated/.
        for rel in SHIPPED:
            os.makedirs(os.path.join(self.dest, os.path.dirname(rel)), exist_ok=True)
            os.symlink(os.path.join(self.root, rel), os.path.join(self.dest, rel))
        code, _, err = self.install()
        self.assertEqual(code, 0, err)
        for rel in SHIPPED:
            self.assertEqual(os.readlink(os.path.join(self.dest, rel)),
                             os.path.join(self.root, party_models.OUT_DIR, rel), rel)

    def test_stale_generated_file_is_not_linked(self):
        stale = os.path.join(self.root, party_models.OUT_DIR, "agents")
        os.makedirs(stale)
        with open(os.path.join(stale, "retired.md"), "w") as f:
            f.write("---\nmodel: x\n---\n")
        code, _, err = self.install()
        self.assertEqual(code, 0, err)
        self.assertFalse(os.path.lexists(os.path.join(self.dest, "agents", "retired.md")),
                         "install.sh must link only rendered copies of current sources")

    def test_uninstall_removes_the_links(self):
        code, _, err = self.install()
        self.assertEqual(code, 0, err)
        code, out, err = self.install("--uninstall")
        self.assertEqual(code, 0, err)
        for rel in SHIPPED:
            self.assertFalse(os.path.lexists(os.path.join(self.dest, rel)), rel)
        for skill in ("party-run", "session-zero"):
            self.assertFalse(os.path.lexists(os.path.join(self.dest, "skills", skill)))
        with open(os.path.join(self.dest, "AGENTS.md"), encoding="utf-8") as f:
            self.assertNotIn("adventure-party", f.read())


class SplitInstallTests(unittest.TestCase):
    """The split layout: party in its own config dir, the plain dir raw.

    Every seam points at a temp dir (OPENCODE_CONFIG_DIR / OPENCODE_BASE_CONFIG_DIR
    / OPENCODE_BIN_DIR), so no test needs the `opencode` binary or the real home.
    """

    MARKER = ".adventure-party"

    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="party-split-test-")
        self.addCleanup(shutil.rmtree, self.tmp)
        self.root = os.path.join(self.tmp, "repo")
        os.makedirs(self.root)
        for name in COPY:
            src = os.path.join(REPO, name)
            if os.path.isdir(src):
                shutil.copytree(src, os.path.join(self.root, name),
                                ignore=shutil.ignore_patterns("__pycache__"))
            else:
                shutil.copy2(src, self.root)
        self.dest = os.path.join(self.tmp, "split-config")   # OPENCODE_CONFIG_DIR
        self.base = os.path.join(self.tmp, "base-config")    # OPENCODE_BASE_CONFIG_DIR
        self.bin = os.path.join(self.tmp, "bin")             # OPENCODE_BIN_DIR
        self.catalog = os.path.join(self.tmp, "catalog.json")
        with open(self.catalog, "w", encoding="utf-8") as f:
            f.write(catalog_json())

    def split_install(self, *args):
        env = dict(os.environ,
                   OPENCODE_CONFIG_DIR=self.dest,
                   OPENCODE_BASE_CONFIG_DIR=self.base,
                   OPENCODE_BIN_DIR=self.bin,
                   **{party_models.CATALOG_ENV: self.catalog})
        p = subprocess.run(["sh", os.path.join(self.root, "install.sh")] + list(args),
                           env=env, cwd=self.tmp, capture_output=True, text=True)
        return p.returncode, p.stdout, p.stderr

    def default_install(self, *args):
        """Run with the REAL defaults, only HOME redirected to a temp dir.

        This is the layout users get: BASE is $HOME/.config/opencode, DEST is
        $HOME/.config-ap/opencode and BIN is $HOME/.local/bin, so the split
        and flat targets are genuinely different directories here (the
        OPENCODE_CONFIG_DIR seam makes them the same dir, which cannot catch
        a wrong flat target).
        """
        drop = ("OPENCODE_CONFIG_DIR", "OPENCODE_BASE_CONFIG_DIR", "OPENCODE_BIN_DIR",
                party_models.CATALOG_ENV)
        env = {k: v for k, v in os.environ.items() if k not in drop}
        env["HOME"] = os.path.join(self.tmp, "home")
        p = subprocess.run(["sh", os.path.join(self.root, "install.sh"), "--no-check"]
                           + list(args), env=env, cwd=self.tmp,
                           capture_output=True, text=True)
        return p.returncode, p.stdout, p.stderr

    def write(self, path, text):
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "w", encoding="utf-8") as f:
            f.write(text)

    def make_base(self, fragment=False, extras=True):
        """A plain config dir to cut over from: rules, shared files, no party.

        fragment=True embeds the party fragment block (the pre-cutover state
        of an --always-on install); extras=True adds plugins/ and
        node_modules/. A user file (notes.md) must survive the cutover.
        """
        os.makedirs(self.base, exist_ok=True)
        self.write(os.path.join(self.base, "opencode.jsonc"), '{ "model": "x" }\n')
        if extras:
            os.makedirs(os.path.join(self.base, "plugins"), exist_ok=True)
            os.makedirs(os.path.join(self.base, "node_modules"), exist_ok=True)
        rules = "MY RULES\nSECOND LINE\n"
        if fragment:
            rules = "TOP\n\n" + fragment_text() + "\n\nTAIL\n"
        self.write(os.path.join(self.base, "AGENTS.md"), rules)
        self.write(os.path.join(self.base, "notes.md"), "user's own file\n")
        return rules

    def marker(self):
        path = os.path.join(self.dest, self.MARKER)
        return read_text(path).strip() if os.path.exists(path) else None

    def assert_base_raw(self):
        # "Raw" means no party *symlinks* remain — a real file with a party
        # name is the user's, and the cleanup must spare it.
        for rel in ("agents/fighter.md", "agents/cleric.md", "agents/wizard.md",
                    "commands/plan.md", "commands/party.md", "commands/long-rest.md",
                    "skills/party-run", "skills/session-zero"):
            self.assertFalse(os.path.islink(os.path.join(self.base, rel)),
                             "the plain dir must stay raw: %s" % rel)
        self.assertNotIn("BEGIN adventure-party",
                         read_text(os.path.join(self.base, "AGENTS.md")))

    def test_split_install_links_shared_and_party_files(self):
        self.make_base()
        code, out, err = self.split_install("--split")
        self.assertEqual(code, 0, err)
        self.assertEqual(set(os.listdir(self.dest)),
                         {"agents", "commands", "skills", "opencode.jsonc", "plugins",
                          "node_modules", "AGENTS.md", "service.json", self.MARKER})
        for name in ("opencode.jsonc", "plugins", "node_modules"):
            self.assertEqual(os.readlink(os.path.join(self.dest, name)),
                             os.path.join(self.base, name),
                             "%s must be a symlink into the plain config dir" % name)
        for rel, value in SHIPPED.items():
            link = os.path.join(self.dest, rel)
            self.assertTrue(os.path.islink(link), rel)
            self.assertEqual(os.readlink(link),
                             os.path.join(self.root, party_models.OUT_DIR, rel),
                             "%s must link the rendered copy, not the source" % rel)
            self.assertEqual(frontmatter_model(link), ["model: " + value], rel)
        for skill in ("party-run", "session-zero"):
            self.assertEqual(os.readlink(os.path.join(self.dest, "skills", skill)),
                             os.path.join(self.root, "skills", skill))
        self.assertEqual(self.marker(), "layout: split")
        # AGENTS.md is a generated real file, not a symlink into the base.
        self.assertFalse(os.path.islink(os.path.join(self.dest, "AGENTS.md")))

    def test_split_renders_agents_md_byte_equal(self):
        rules = self.make_base()
        code, out, err = self.split_install("--split")
        self.assertEqual(code, 0, err)
        expected = rules.rstrip("\n") + "\n\n" + fragment_text() + "\n"
        self.assertEqual(read_text(os.path.join(self.dest, "AGENTS.md")), expected,
                         "the rendered AGENTS.md must be strip_fragment(base) + fragment, "
                         "byte for byte")

    def test_split_render_moves_an_existing_fragment_to_the_end(self):
        # The pre-cutover BASE carries the fragment mid-file; the render must
        # keep exactly one copy, at the end, with the base rules intact.
        self.make_base(fragment=True)
        code, out, err = self.split_install("--split")
        self.assertEqual(code, 0, err)
        text = read_text(os.path.join(self.dest, "AGENTS.md"))
        self.assertEqual(text.count("<!-- BEGIN adventure-party"), 1)
        self.assertTrue(text.endswith(fragment_text() + "\n"))
        self.assertIn("TOP", text)
        self.assertIn("TAIL", text)

    def test_split_skips_base_extras_that_are_absent(self):
        # A stock machine has no plugins/ or node_modules/: no dangling links.
        self.make_base(extras=False)
        code, out, err = self.split_install("--split")
        self.assertEqual(code, 0, err)
        for name in ("plugins", "node_modules"):
            self.assertFalse(os.path.lexists(os.path.join(self.dest, name)), name)
        self.assertTrue(os.path.islink(os.path.join(self.dest, "opencode.jsonc")))

    def test_split_cleans_the_base_but_spares_the_users_files(self):
        self.make_base(fragment=True)
        # Links a pre-.generated/ install would have left in the plain dir.
        os.makedirs(os.path.join(self.base, "agents"), exist_ok=True)
        os.makedirs(os.path.join(self.base, "commands"), exist_ok=True)
        os.makedirs(os.path.join(self.base, "skills"), exist_ok=True)
        os.symlink(os.path.join(self.root, "agents", "fighter.md"),
                   os.path.join(self.base, "agents", "fighter.md"))
        os.symlink(os.path.join(self.root, "commands", "party.md"),
                   os.path.join(self.base, "commands", "party.md"))
        os.symlink(os.path.join(self.root, "skills", "party-run"),
                   os.path.join(self.base, "skills", "party-run"))
        # A real file with a party name is the user's, not ours: it stays.
        self.write(os.path.join(self.base, "agents", "cleric.md"), "my own cleric\n")
        code, out, err = self.split_install("--split")
        self.assertEqual(code, 0, err)
        for rel in ("agents/fighter.md", "commands/party.md", "skills/party-run"):
            self.assertFalse(os.path.lexists(os.path.join(self.base, rel)), rel)
        self.assertEqual(read_text(os.path.join(self.base, "agents", "cleric.md")),
                         "my own cleric\n")
        self.assertEqual(read_text(os.path.join(self.base, "notes.md")),
                         "user's own file\n")
        # The strip must take only the fragment: the base rules stay.
        base_agents = read_text(os.path.join(self.base, "AGENTS.md"))
        self.assertIn("TOP", base_agents)
        self.assertIn("TAIL", base_agents)
        self.assert_base_raw()

    def test_split_pins_a_service_port_so_the_variants_do_not_collide(self):
        # Both variants derive the service port from the shared data dir, so
        # left alone the plain and AP services collide on one port — found in
        # the field 2026-12-05, when the AP service timed out against the
        # plain one. The split install must pin an explicit port: service.json
        # in the config dir is the per-variant pin opencode reads.
        self.make_base()
        code, out, err = self.split_install("--split")
        self.assertEqual(code, 0, err)
        path = os.path.join(self.dest, "service.json")
        self.assertTrue(os.path.exists(path),
                        "the split install must pin a service port in %s" % path)
        with open(path, encoding="utf-8") as f:
            port = json.load(f)["port"]
        self.assertIsInstance(port, int)
        self.assertTrue(49400 <= port <= 49900,
                        "pinned port %r is outside the installer's range" % port)

    def test_a_rerun_keeps_the_pinned_service_port(self):
        # A re-run must not move a running service's port, and the pin must
        # merge into service.json, not clobber what opencode keeps beside it.
        self.make_base()
        self.write(os.path.join(self.dest, "service.json"),
                   '{ "port": 42000, "password": "secret" }\n')
        code, out, err = self.split_install("--split")
        self.assertEqual(code, 0, err)
        with open(os.path.join(self.dest, "service.json"), encoding="utf-8") as f:
            data = json.load(f)
        self.assertEqual(data["port"], 42000,
                         "a re-run must keep the existing pin, not rescan")
        self.assertEqual(data["password"], "secret",
                         "the pin merges into service.json, it does not replace it")

    def test_bare_rerun_refreshes_the_split(self):
        # Stickiness: with the split marker in place, a bare ./install.sh
        # (a forgotten flag) must refresh the split, never re-pollute the base.
        self.make_base()
        code, _, err = self.split_install("--split")
        self.assertEqual(code, 0, err)
        rendered = read_text(os.path.join(self.dest, "AGENTS.md"))
        os.unlink(os.path.join(self.dest, "agents", "fighter.md"))
        code, out, err = self.split_install()
        self.assertEqual(code, 0, err)
        self.assertTrue(os.path.islink(os.path.join(self.dest, "agents", "fighter.md")),
                        "a bare re-run must refresh the split layout")
        self.assertEqual(self.marker(), "layout: split")
        self.assertEqual(read_text(os.path.join(self.dest, "AGENTS.md")), rendered,
                         "the render must be byte-stable across runs")
        self.assert_base_raw()

    def test_default_layouts_put_flat_in_base_and_split_in_its_own_dir(self):
        # With no env override the two layouts must target different dirs:
        # flat rides ~/.config/opencode (BASE), the party rides
        # ~/.config-ap/opencode (DEST). The split tests set OPENCODE_CONFIG_DIR,
        # which collapses DEST and FLAT into one dir and cannot catch a flat
        # target wired to the wrong path.
        home = os.path.join(self.tmp, "home")
        base = os.path.join(home, ".config", "opencode")
        dest = os.path.join(home, ".config-ap", "opencode")
        self.write(os.path.join(base, "opencode.jsonc"), '{ "model": "x" }\n')
        self.write(os.path.join(base, "AGENTS.md"), "MY RULES\n")

        # No marker anywhere => flat, today's fresh install into the plain dir.
        code, out, err = self.default_install()
        self.assertEqual(code, 0, err)
        self.assertTrue(os.path.islink(os.path.join(base, "agents", "fighter.md")))
        self.assertEqual(read_text(os.path.join(base, self.MARKER)).strip(), "layout: flat")
        self.assertFalse(os.path.exists(dest), "nothing may be written to the split dir yet")

        # --split moves the party into its own config dir, sharing only the
        # config file, and leaves the plain dir raw.
        code, out, err = self.default_install("--split")
        self.assertEqual(code, 0, err)
        self.assertEqual(os.readlink(os.path.join(dest, "opencode.jsonc")),
                         os.path.join(base, "opencode.jsonc"))
        self.assertFalse(os.path.islink(os.path.join(base, "agents", "fighter.md")),
                         "the plain dir must stay raw")
        self.assertNotIn("BEGIN adventure-party",
                         read_text(os.path.join(base, "AGENTS.md")))
        self.assertTrue(os.path.islink(os.path.join(home, ".local", "bin", "opencode-ap")))

        # A bare re-run refreshes the split — never the plain dir.
        code, out, err = self.default_install()
        self.assertEqual(code, 0, err)
        self.assertEqual(read_text(os.path.join(dest, self.MARKER)).strip(), "layout: split")
        self.assertFalse(os.path.islink(os.path.join(base, "agents", "fighter.md")))

        # --always-on switches back: the party rides the plain dir again, and
        # the split marker is dropped so the switch sticks.
        code, out, err = self.default_install("--always-on")
        self.assertEqual(code, 0, err)
        self.assertTrue(os.path.islink(os.path.join(base, "agents", "fighter.md")),
                        "--always-on must install the party into BASE")
        self.assertEqual(read_text(os.path.join(base, self.MARKER)).strip(), "layout: flat")
        self.assertFalse(os.path.exists(os.path.join(dest, self.MARKER)),
                         "the stale split marker must be dropped")

    def test_split_marker_wins_over_a_leftover_flat_marker(self):
        # The safety property's ordering: if both markers exist, the split one
        # wins. Otherwise a bare run would install flat into the plain dir.
        home = os.path.join(self.tmp, "home")
        base = os.path.join(home, ".config", "opencode")
        dest = os.path.join(home, ".config-ap", "opencode")
        self.write(os.path.join(base, "opencode.jsonc"), '{ "model": "x" }\n')
        self.write(os.path.join(base, "AGENTS.md"), "MY RULES\n")
        code, _, err = self.default_install("--split")
        self.assertEqual(code, 0, err)

        # Simulate a leftover flat marker beside the split one.
        self.write(os.path.join(base, self.MARKER), "layout: flat\n")
        code, _, err = self.default_install()
        self.assertEqual(code, 0, err)
        self.assertEqual(read_text(os.path.join(dest, self.MARKER)).strip(), "layout: split")
        self.assertFalse(os.path.islink(os.path.join(base, "agents", "fighter.md")),
                         "a bare run with a leftover flat marker must not re-pollute BASE")
        self.assertFalse(os.path.exists(os.path.join(base, self.MARKER)),
                         "the stale flat marker must be removed")

    def test_always_on_after_split_is_an_explicit_switch(self):
        self.make_base()
        code, _, err = self.split_install("--split")
        self.assertEqual(code, 0, err)
        code, out, err = self.split_install("--always-on")
        self.assertEqual(code, 0, err)
        self.assertEqual(self.marker(), "layout: flat",
                         "--always-on must rewrite the marker, not leave split sticky")
        code, out, err = self.split_install()  # bare: refreshes flat now
        self.assertEqual(code, 0, err)
        self.assertTrue(os.path.islink(os.path.join(self.dest, "agents", "fighter.md")))
        self.assertEqual(self.marker(), "layout: flat")
        self.assert_base_raw()

    def test_split_uninstall_removes_the_split_layout(self):
        self.make_base()
        code, _, err = self.split_install("--split")
        self.assertEqual(code, 0, err)
        code, out, err = self.split_install("--uninstall")
        self.assertEqual(code, 0, err)
        for rel in SHIPPED:
            self.assertFalse(os.path.lexists(os.path.join(self.dest, rel)), rel)
        for skill in ("party-run", "session-zero"):
            self.assertFalse(os.path.lexists(os.path.join(self.dest, "skills", skill)))
        for name in ("opencode.jsonc", "plugins", "node_modules"):
            self.assertFalse(os.path.lexists(os.path.join(self.dest, name)), name)
        self.assertNotIn("BEGIN adventure-party",
                         read_text(os.path.join(self.dest, "AGENTS.md")))
        self.assertIsNone(self.marker())
        self.assertFalse(os.path.lexists(os.path.join(self.dest, "service.json")),
                         "uninstall removes the pinned service port")
        self.assertFalse(os.path.lexists(os.path.join(self.bin, "opencode-ap")))
        self.assert_base_raw()

    def test_wrapper_lands_in_the_bin_dir(self):
        self.make_base()
        code, out, err = self.split_install("--split")
        self.assertEqual(code, 0, err)
        wrapper = os.path.join(self.bin, "opencode-ap")
        self.assertTrue(os.path.islink(wrapper))
        self.assertEqual(os.readlink(wrapper),
                         os.path.join(self.root, "tools", "opencode-ap"))
        # Shape only: no `opencode` binary in tests, so the wrapper is never run.
        script = os.path.join(self.root, "tools", "opencode-ap")
        text = read_text(script)
        for needle in ('export XDG_CONFIG_HOME="$HOME/.config-ap"',
                       'export XDG_STATE_HOME="$HOME/.local/state-ap"',
                       'exec opencode "$@"'):
            self.assertIn(needle, text)
        self.assertTrue(os.access(script, os.X_OK), "the wrapper must be executable")
        self.assertEqual(subprocess.run(["sh", "-n", script]).returncode, 0)


class SourcePlaceholderTests(unittest.TestCase):

    def test_sources_carry_the_role_placeholder(self):
        # The sources must not name a model: install.sh stamps the real one in
        # from party-models.jsonc. A model written here would be overwritten
        # on every install, and a personal one would leak into the repo.
        for role, rel in party_models.ROLES.items():
            self.assertEqual(frontmatter_model(os.path.join(REPO, rel)),
                             ["model: party-models:" + role], rel)


if __name__ == "__main__":
    unittest.main()
