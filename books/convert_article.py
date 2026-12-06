# 記事の図を、やねうら王のテキスト定跡へ試しに書き出す。
# 評価値と読みの深さは記事に無いので 0。件数は count に入れる。

import argparse
import re
from pathlib import Path

import shogi

FIGURE = re.compile(
    r'<figure class="kyokumen"\s*(.*?)\s*></figure>',
    re.S,
)
ATTR = re.compile(r'data-([a-z]+)="([^"]*)"')
HEAD = re.compile(r"^(#{2,6})\s+(.+)$", re.M)
COUNT = re.compile(r"(\d+)\s*件")


def attrs(body):
    return {key: value for key, value in ATTR.findall(body)}


def one_move(parent, child):
    before = shogi.Board(parent)
    after = shogi.Board(child)
    for move in before.legal_moves:
        trial = shogi.Board(before.sfen())
        trial.push(move)
        if trial.sfen() == after.sfen():
            return move.usi()
    return None


def convert(path):
    text = Path(path).read_text(encoding="utf-8")
    figures = []
    for match in FIGURE.finditer(text):
        item = attrs(match.group(1))
        item["at"] = match.start()
        figures.append(item)
    headings = [(match.start(), len(match.group(1)), match.group(2).strip()) for match in HEAD.finditer(text)]
    notes = []
    lines = {}
    if not figures:
        notes.append("図が無い")
        return lines, notes
    root = figures[0].get("sfen")
    if not root:
        notes.append("最初の図に SFEN が無い")
        return lines, notes
    levels = [0]
    for figure in figures[1:]:
        earlier = [item for item in headings if item[0] < figure["at"]]
        levels.append(earlier[-1][1] if earlier else 0)
    for figure, level in zip(figures[1:], levels[1:]):
        sfen = figure.get("sfen")
        title = ""
        earlier = [item for item in headings if item[0] < figure["at"]]
        if earlier:
            title = earlier[-1][2]
        if not sfen:
            notes.append("SFEN の無い図がある")
            continue
        count = 0
        found = COUNT.search(title)
        if found:
            count = int(found.group(1))
        else:
            notes.append("件数の無い見出し: %s" % title)
        origin = root
        for previous, previous_level in zip(figures, levels):
            if previous["at"] >= figure["at"]:
                break
            if previous.get("sfen") and previous_level < level:
                origin = previous["sfen"]
        usi = one_move(origin, sfen)
        if not usi:
            notes.append("1手で繋がらない: %s" % title)
            continue
        lines.setdefault(origin, {})[usi] = count
    if len(figures) == 1:
        notes.append("候補手の図が無く、基本図だけ")
    return lines, notes


def write_db(lines, out):
    out = Path(out)
    out.parent.mkdir(parents=True, exist_ok=True)
    with out.open("w", encoding="ascii", newline="\n") as handle:
        handle.write("#YANEURAOU-DB2016 1.00\n")
        for sfen, moves in lines.items():
            handle.write("sfen %s\n" % sfen)
            for usi, count in moves.items():
                handle.write("%s none 0 0 %d\n" % (usi, count))
    return out


def export_all(root, dest):
    """記事ごとにテキスト定跡を書く。図が候補手まで無い記事も、結果だけ残す。"""
    root = Path(root)
    dest = Path(dest)
    rows = []
    for path in sorted(root.rglob("index.md")):
        if "_trial" in path.parts or "_converted" in path.parts:
            continue
        lines, notes = convert(path)
        rel = path.relative_to(root).with_suffix(".db")
        moves = sum(len(item) for item in lines.values())
        if lines:
            write_db(lines, dest / rel)
        rows.append((str(rel.with_suffix("")), len(lines), moves, notes))
        print("article", rel.with_suffix(""), "positions", len(lines), "moves", moves)
        for note in notes:
            print("note", note)
    report = dest / "結果.txt"
    report.parent.mkdir(parents=True, exist_ok=True)
    with report.open("w", encoding="utf-8", newline="\n") as handle:
        for name, positions, moves, notes in rows:
            handle.write("%s\t局面%d\t手%d\t%s\n" % (name, positions, moves, " / ".join(notes)))
    print("articles", len(rows), "wrote", report)
    return rows


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("article", nargs="?")
    parser.add_argument("--out")
    parser.add_argument("--all", action="store_true")
    args = parser.parse_args()
    if args.all:
        root = Path(__file__).resolve().parent / "shogidb2-joseki"
        export_all(root, root / "_converted")
        return
    if not args.article or not args.out:
        raise SystemExit("記事のパスと --out を指定する")
    lines, notes = convert(args.article)
    out = write_db(lines, args.out)
    print("positions", len(lines), "moves", sum(len(item) for item in lines.values()))
    for note in notes:
        print("note", note)
    print("wrote", out)


if __name__ == "__main__":
    main()
