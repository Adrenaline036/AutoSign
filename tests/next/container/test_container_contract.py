from pathlib import Path

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[2]


def test_inputs():
    from build_context import inventory

    files = dict(inventory())
    assert len(files) == 50
    assert files["LICENSE"] == (ROOT/"LICENSE").read_bytes()
    assert "frontend/favicon.svg" in files
    assert {"frontend/index.html", "src/autosign/__main__.py"} <= files.keys()
    assert not any("autosign_next" in p or ".env" in p or "data/" in p for p in files)
    assert {"Dockerfile", "docker-entrypoint.sh", "requirements.docker.lock"} <= files.keys()
    assert not any(name.startswith("tests/") for name in files)
    ignore = (ROOT/".dockerignore").read_text().splitlines()
    assert ignore == ["**"] + ["!" + name for name in sorted(files)]


def test_image():
    source = (ROOT/"Dockerfile").read_text()
    assert "@sha256:" in source and "USER autosign" in source
    assert "COPY ." not in source and "EXPOSE 8000" in source
    assert "tigervnc-standalone-server" in source and "novnc" in source
    assert "x11vnc" not in source and "no-sandbox" not in source


def test_imports():
    from autosign.novnc import IMPORT

    sample = """/* text
     * from 'ar' written by the original author */
    import A from "./a.js";
    import "../vendor/c.js";
    export {b} from "./b.js";
    """
    assert IMPORT.findall(sample) == ["./a.js", "../vendor/c.js", "./b.js"]
