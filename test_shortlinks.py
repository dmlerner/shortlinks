import unittest

from discover import exposed_from_serve
from shortlinks import Link, fuzzy, merge, parse_links, parse_overrides, resolve, split_path

LINKS = parse_links("""
# comment
todo   https://example/todo/   Magic to-do
piano  https://example/piano   Piano practice
pics   ~/pics.html             Photos
""")


def names(ls: list[Link]) -> list[str]:
    return [l.name for l in ls]


class Resolve(unittest.TestCase):
    def test_parse(self):
        self.assertEqual(names(LINKS), ["todo", "piano", "pics"])
        self.assertEqual(LINKS[0].title, "Magic to-do")
        self.assertTrue(LINKS[0].is_url)
        self.assertFalse(LINKS[2].is_url)

    def test_exact(self):
        self.assertEqual(names(resolve(LINKS, "todo")), ["todo"])

    def test_unique_prefix(self):
        self.assertEqual(names(resolve(LINKS, "t")), ["todo"])
        self.assertEqual(names(resolve(LINKS, "pia")), ["piano"])

    def test_ambiguous_prefix(self):
        self.assertEqual(names(resolve(LINKS, "p")), ["piano", "pics"])

    def test_case_insensitive(self):
        self.assertEqual(names(resolve(LINKS, "PI")), ["piano", "pics"])

    def test_exact_beats_longer_names(self):
        links = parse_links("p https://x/p P\npiano https://x/piano Piano")
        self.assertEqual(names(resolve(links, "p")), ["p"])

    def test_no_match(self):
        self.assertEqual(resolve(LINKS, "zz"), [])


class Fuzzy(unittest.TestCase):
    LINKS = parse_links("""
todo   https://x/todo   To-do
piano  https://x/piano  Piano
pics   ~/pics.html      Photos
dash   https://x/dash   Dash
chat   https://x/chat   Chat
ha             https://x/ha  HA
homeassistant  https://x/ha  HA
""")

    def f(self, key):
        return names(fuzzy(self.LINKS, key))

    def test_swap(self):
        self.assertEqual(self.f("tood"), ["todo"])
        self.assertEqual(self.f("piaon"), ["piano"])

    def test_missing_extra_wrong_letter(self):
        self.assertEqual(self.f("tdo"), ["todo"])
        self.assertEqual(self.f("dsah"), ["dash"])
        self.assertEqual(self.f("chst"), ["chat"])

    def test_prefix_with_typo(self):
        self.assertEqual(self.f("hmoeass"), ["homeassistant"])

    def test_aliases_one_target(self):
        self.assertEqual(self.f("homeasistant"), ["homeassistant"])

    def test_ambiguous_lists_all(self):
        self.assertEqual(sorted(self.f("pias")), ["piano", "pics"])
        self.assertEqual(self.f("pina"), ["piano"])

    def test_too_far_or_too_short(self):
        self.assertEqual(self.f("zzzz"), [])
        self.assertEqual(self.f("tx"), [])
        self.assertEqual(self.f("toast"), [])

    def test_case(self):
        self.assertEqual(self.f("TOOD"), ["todo"])


SERVE = {
    "TCP": {"443": {"HTTPS": True}, "80": {"HTTP": True}, "8444": {"HTTPS": True}, "8445": {"HTTPS": True}},
    "Web": {
        "h.ts.net:443": {"Handlers": {"/notes/": {"Proxy": "http://127.0.0.1:8765/notes"}}},
        "h.ts.net:80": {"Handlers": {"/todo": {"Path": "/var/www/todo.html"}}},
        "h.ts.net:8444": {"Handlers": {"/mealprep": {"Proxy": "http://127.0.0.1:8766"}}},
        "h.ts.net:8445": {"Handlers": {"/": {"Proxy": "http://127.0.0.1:8377"}}},
    },
}


class Discover(unittest.TestCase):
    def test_from_serve(self):
        got = {e.name: e.url for e in exposed_from_serve(SERVE, {8377: "magic-todo.service"})}
        self.assertEqual(got, {
            "notes": "https://h.ts.net/notes/",          # 443: no port; name from the path
            "mealprep": "https://h.ts.net:8444/mealprep/",  # slash added: relative URLs work
            "magic-todo": "https://h.ts.net:8445/",    # root handler: name from the unit
        })                                             # static Path handlers are skipped

    def test_unknown_unit_falls_back_to_port(self):
        names = [e.name for e in exposed_from_serve(SERVE, {})]
        self.assertIn("port8445", names)


class Merge(unittest.TestCase):
    FOUND = [Link("magic-todo", "https://h:8445/", "Magic to-do"),
             Link("piano-practice", "https://h:8446/", "Piano"),
             Link("castgroups", "https://h:8447/", "Cast")]

    def test_alias_into_url_replaces_discovered(self):
        overrides, hidden = parse_overrides("todo https://h:8445/ T\npiano https://h:8446/tablet P\n-castgroups")
        self.assertEqual(names(merge(self.FOUND, overrides, hidden)), ["todo", "piano"])

    def test_same_name_override_wins(self):
        merged = merge(self.FOUND, parse_links("magic-todo https://elsewhere/ X"), set())
        self.assertEqual([(l.name, l.target) for l in merged if l.name == "magic-todo"],
                         [("magic-todo", "https://elsewhere/")])

    def test_unrelated_url_does_not_replace(self):
        merged = merge(self.FOUND, parse_links("todo2 https://h:84450/ X"), set())
        self.assertEqual(len(merged), 4)


class Words(unittest.TestCase):
    LINKS = parse_links("""
books  https://x/books   Audiobooks
todo   https://x/todo    To-do
hdd    https://g/d/hdd-temps   HDD temperatures (Grafana)
drive  https://g/d/drive-health  Drive health SMART (Grafana)
""")

    def r(self, key):
        return names(resolve(self.LINKS, key)) or ["~"] + names(fuzzy(self.LINKS, key))

    def test_title_words(self):
        self.assertEqual(self.r("temper"), ["hdd"])
        self.assertEqual(self.r("temps"), ["~", "hdd"])
        self.assertEqual(self.r("smart"), ["drive"])
        self.assertEqual(self.r("grafana"), ["hdd", "drive"])

    def test_typo_of_a_word(self):
        self.assertEqual(self.r("tempratures"), ["~", "hdd"])
        self.assertEqual(self.r("audibooks"), ["~", "books"])

if __name__ == "__main__":
    unittest.main()

class SplitPath(unittest.TestCase):
    def test_rest_keeps_double_slashes(self):
        # d/todo/<text with a pasted link> (magic-todo todo kctb): 'https://' must not become 'https:/'
        self.assertEqual(split_path("/todo/i%20see%20https://desktop:8445/"),
                         ("todo", "i%20see%20https://desktop:8445/"))
        self.assertEqual(split_path("/todo"), ("todo", ""))
        self.assertEqual(split_path("/todo/"), ("todo", ""))
        self.assertEqual(split_path("//todo//buy%20milk"), ("todo", "buy%20milk"))
        self.assertEqual(split_path("/dash/a/b/"), ("dash", "a/b/"))


class Files(unittest.TestCase):
    def setUp(self):
        import tempfile
        from pathlib import Path
        self.tmp = tempfile.TemporaryDirectory()
        base = Path(self.tmp.name)
        self.life = base / "life"
        (self.life / "a b").mkdir(parents=True)
        (self.life / "a b" / "x y.jpg").write_bytes(b"img")
        (base / "secret.txt").write_text("no")
        (self.life / "escape").symlink_to(base / "secret.txt")

    def tearDown(self):
        self.tmp.cleanup()

    def test_life_file(self):
        from shortlinks import life_file
        self.assertEqual(life_file("a%20b/x%20y.jpg", self.life).name, "x y.jpg")
        self.assertTrue(life_file("", self.life).is_dir())
        self.assertIsNone(life_file("nope.jpg", self.life))

    def test_no_escape(self):
        from shortlinks import life_file
        self.assertIsNone(life_file("../secret.txt", self.life))
        self.assertIsNone(life_file("a b/../../secret.txt", self.life))
        self.assertIsNone(life_file("escape", self.life))

    def test_secrets_refused(self):
        from shortlinks import is_secret, life_file
        for rel in ["devtools/spam/token.pickle", "devtools/spam/credentials.json",
                    "devtools/credentials/githubtokennew", "devtools/credentials",
                    "private/accounting/automation/.simplefin_access_url",
                    "private/accounting/data/bankfeed/2026-12-16.json",
                    "home-automation/unifi/.env", "home-automation/unifi/backup-1.unf",
                    "home-automation/network/networksegmentation/auth_payload.json",
                    "home-automation/network/networksegmentation/mfa_payload.json",
                    "home-automation/network/networksegmentation/cookies2.txt",
                    "homeassistant/secrets.yaml", "x/client_secret_123.json", "x/tplink.env",
                    "x/.hidden/readme.md"]:
            self.assertTrue(is_secret(rel), rel)
        for rel in ["devtools/security-audit/docs/security-audit-report.md", "a b/x y.jpg",
                    "private/accounting/data", "health/report.pdf", ""]:
            self.assertFalse(is_secret(rel), rel)
        (self.life / "a b" / "token.pickle").write_bytes(b"t")
        (self.life / "innocent").symlink_to(self.life / "a b" / "token.pickle")
        self.assertIsNone(life_file("a%20b/token.pickle", self.life))
        self.assertIsNone(life_file("innocent", self.life))

    def test_file_url(self):
        from shortlinks import file_url
        want = "https://d.example.ts.net/files/a%20b/x%20y.jpg"
        self.assertEqual(file_url(self.life / "a b" / "x y.jpg", self.life), want)
        import os
        cwd = os.getcwd()
        os.chdir(self.life.parent)
        try:
            self.assertEqual(file_url("life/a b/x y.jpg", self.life), want)
        finally:
            os.chdir(cwd)
