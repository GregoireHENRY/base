"""Paths as each computer gives them (C:\\x from Windows, /x from the Mac), compared on the hub whatever it runs on."""

from base.hub import projects as proj
from base.hub.server import locate

PROJECTS = [
    {"id": "sim", "paths": {"home": "C:/projects/sim", "work": "~/projects/sim"}, "agents": []},
    {"id": "base", "paths": {"home": "~/projects/base", "work": "~/projects/base"}, "agents": []},
    {"id": "everything", "paths": {"home": "C:\\projects"}, "agents": []},
]


def test_windows_paths_compare_without_case_or_slashes():
    assert proj.within("C:\\projects\\sim\\out", "C:/projects/sim") == "out"
    assert proj.within("c:\\Projects\\SIM", "C:/projects/sim") == ""
    assert proj.within("C:\\projects\\sim2", "C:/projects/sim") is None
    assert proj.within("C:\\x\\y", "C:\\") == "x/y"
    assert proj.same("C:\\projects\\BIKE\\", "c:/projects/bike")


def test_other_paths_compare_as_they_are():
    assert proj.within("/Users/alex/projects/sim/out", "/Users/alex/projects/sim/") == "out"
    assert proj.within("/Users/alex/projects/sim", "/Users/alex/projects/Sim") is None
    assert proj.within("/Users/alex/x", "/") == "Users/alex/x"
    assert proj.within("/x\\y", "/x") is None  # a backslash is part of a name there


def test_project_of_on_each_computer():
    win, mac = "C:\\Users\\alex", "/Users/alex"
    assert proj.project_of(PROJECTS, "home", "c:\\projects\\sim\\out", "", win) == "sim"  # the deepest
    assert proj.project_of(PROJECTS, "home", "C:\\projects\\recipes", "", win) == "everything"
    assert proj.project_of(PROJECTS, "home", "C:\\Users\\alex\\projects\\base", "", win) == "base"
    assert proj.project_of(PROJECTS, "home", "D:\\elsewhere", "", win) is None
    assert proj.project_of(PROJECTS, "work", "/Users/alex/projects/sim", "", mac) == "sim"
    assert proj.guess_id("C:\\projects\\Games") == "games"
    assert proj.guess_id("/Users/alex/projects/x/") == "x"
    assert proj.guess_id("") == "misc"


def test_result_paths_made_absolute_in_their_computers_style():
    assert proj.absolute("out/a.png", "C:\\projects\\sim") == "C:\\projects\\sim\\out\\a.png"
    assert proj.absolute("C:/other/b.png", "C:\\projects\\sim") == "C:\\other\\b.png"
    assert proj.absolute("out/a.png", "/Users/alex/projects/sim") == "/Users/alex/projects/sim/out/a.png"
    assert proj.absolute("/tmp/b.png", "/Users/alex") == "/tmp/b.png"


def test_locate_in_a_windows_nodes_roots():
    snap = {"roots": [{"name": "windows", "path": "C:\\Users\\alex"}, {"name": "projects", "path": "C:\\projects"},
                      {"name": "sim", "path": "C:\\projects\\sim"}]}
    assert locate(snap, "C:\\projects\\recipes\\out\\a.png") == ("projects", "recipes/out/a.png")
    assert locate(snap, "C:\\projects\\sim\\out\\a.png") == ("sim", "out/a.png")  # the deepest root
    assert locate(snap, "c:/users/alex/Documents/x.pdf") == ("windows", "Documents/x.pdf")
    assert locate(snap, "D:\\x") is None


TOML = """# The user's projects
# work

[[project]]
id = "sim"
name = "sim"
area = "work"
paths = { work = "~/projects/sim" }
agents = ["work-sim", "home-sim"]   # session names
results = ["out/*.png"]

[[project]]
id = "base"
name = "base"
area = "work"
agents = ["work-main", "home-main"]

[[project]]
id = "recipes"
name = "recipes"
area = "personal"
paths = { home = "C:/projects/recipes" }
"""


def test_renamed_and_given_sessions_from_the_site_the_rest_of_projects_toml_kept(tmp_path):
    f = tmp_path / "projects.toml"
    f.write_bytes(TOML.replace("\n", "\r\n").encode())  # Windows line ends: kept as they are
    proj.rename(f, "sim", 'sim "v2"')
    proj.assign(f, "home-main", "recipes")  # out of base, into recipes, which had no agents line
    proj.assign(f, "home-sim", None)  # out of every list: its folder decides again
    text = f.read_bytes().decode()
    assert "\n" not in text.replace("\r\n", "")
    assert text.startswith("# The user's projects") and "# session names" in text
    ps = {p["id"]: p for p in proj.load(f)}
    assert ps["sim"]["name"] == 'sim "v2"' and ps["sim"]["results"] == ["out/*.png"]
    assert (ps["sim"]["agents"], ps["base"]["agents"], ps["recipes"]["agents"]) == (["work-sim"], ["work-main"], ["home-main"])
    # a session's Claude app title counts as well as its registry name
    assert proj.project_of(list(ps.values()), "home", "C:/elsewhere", "main-01", None, "home-main") == "recipes"


def test_an_edit_projects_toml_cannot_take_is_refused_and_nothing_written(tmp_path):
    f = tmp_path / "projects.toml"
    f.write_text('[[project]]\nid = "a"\nagents = [\n  "x",\n]\n', encoding="utf-8")
    before = f.read_text(encoding="utf-8")
    for edit in (lambda: proj.assign(f, "y", "a"),  # agents on several lines: by hand
                 lambda: proj.assign(f, "y", "nope"), lambda: proj.rename(f, "nope", "x"), lambda: proj.rename(f, "a", " ")):
        try:
            edit()
            raise AssertionError("taken")
        except proj.EditError:
            pass
    assert f.read_text(encoding="utf-8") == before
