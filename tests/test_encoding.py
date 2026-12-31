import pathlib

ROOT = pathlib.Path(__file__).resolve().parents[1]


def test_text_io_declares_utf8():
    offenders = []
    for path in list((ROOT / "smartdoor").rglob("*.py")) + list((ROOT / "tests").glob("*.py")):
        if path.name == "test_encoding.py":
            continue
        for number, line in enumerate(path.read_text(encoding="utf-8").splitlines(), 1):
            if ".read_text()" in line or ("text=True" in line and "encoding" not in line):
                offenders.append(f"{path.relative_to(ROOT)}:{number}")
    assert offenders == []
