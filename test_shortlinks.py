import unittest

from discover import exposed_from_serve
from shortlinks import Link, merge, parse_links, parse_overrides, resolve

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
            "mealprep": "https://h.ts.net:8444/mealprep",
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


if __name__ == "__main__":
    unittest.main()
