#!/usr/bin/env python3
"""Rebuild the offline dictionary from a prepared website checkout."""
import argparse
import gzip
import json
import re
from collections import defaultdict
from pathlib import Path
from tempfile import TemporaryDirectory
from zipfile import ZIP_DEFLATED, ZipFile

from prepare_learning_assets import ARCHIVE, MANIFEST, PIN, read_snapshot, sha256


def packed(value):
    data = json.dumps(value, ensure_ascii=False, separators=(",", ":")).encode()
    return gzip.compress(data, compresslevel=9, mtime=0)


def unpacked(data):
    return json.loads(gzip.decompress(data))


def update_source_links(files):
    app = files["app.js"].decode()
    # Keep the transpiled Android reader while exposing the same book links as the site.
    replacements = {
        "E(s.title.split('.').pop().toUpperCase().slice(0,5))":
            "E(s.originalBook?'词典':s.title.split('.').pop().toUpperCase().slice(0,5))",
        "${E(s.path)}${s.locations.length?' · '+E(s.locations.join(' / ')):''}":
            "${[s.path,s.locations.join(' / ')].filter(Boolean).map(E).join(' · ')}",
        "a.parsePriority.rank-b.parsePriority.rank);const pg":
            "a.parsePriority.rank-b.parsePriority.rank);else items.sort((a,b)=>Number(!!b.originalBook)-Number(!!a.originalBook));const pg",
        "<dl><dt>原始目录</dt><dd>${E(s.path)}</dd><dt>方言标签</dt>":
            "<dl>${s.path?`<dt>原始目录</dt><dd>${E(s.path)}</dd>`:''}<dt>方言标签</dt>",
        '<div class="detail-actions">${sourceLink(s.id)}<button data-copy=':
            '<div class="detail-actions">${sourceLink(s.id)}${s.originalBook&&s.url?`<a href="${E(s.url)}" target="_blank" rel="noopener">打开校订词表 ↗</a>`: \'\'}<button data-copy=',
        "s.status.includes('词表')?'可通过“检索本来源词条”查看词汇。'":
            "(s.originalBook||s.status.includes('词表'))?'可通过“检索本来源词条”查看词汇。'",
    }
    if "打开校订词表 ↗" not in app:
        for old, new in replacements.items():
            if app.count(old) != 1:
                raise ValueError(f"Cannot locate Android source-page field: {old}")
            app = app.replace(old, new, 1)
        start = app.index("function sourceLink(")
        end = app.index("function ", start + len("function "))
        app = (
            app[:start]
            + """function sourceLink(id,label){
 const source=S[id];
 if(!source)return '';
 const url=source.originalBook||source.url;
 if(!url)return '';
 return `<a href="${E(url)}" target="_blank" rel="noopener">${label||(source.originalBook?'打开原书 ↗':'打开来源原件 ↗')}</a>`;
}
"""
            + app[end:]
        )
        files["app.js"] = app.encode()
        labels = {"打开原书 ↗": "Open the original book ↗",
                  "打开校订词表 ↗": "Open the reviewed word list ↗"}
        files["ui-translations.js"] += (
            "\nObject.assign(UI_TRANSLATIONS," + json.dumps(labels, ensure_ascii=False) + ");\n"
        ).encode()


def rebuild(site, source_revision):
    files = read_snapshot()
    manifest = json.loads(files[MANIFEST])
    records = {item["path"]: item for item in manifest["files"]}
    prepared = site / "prepared"
    core = unpacked((prepared / "core.json.gz").read_bytes())
    chunks = defaultdict(list)
    for word in core["words"]:
        chunks[word["_chunk"]].append(word["id"])
    for name in list(files):
        match = re.fullmatch(r"prepared/words-(\d+)\.json\.gz", name)
        if match and int(match[1]) not in chunks:
            del files[name], records[name]
    for chunk, ids in chunks.items():
        name = f"prepared/words-{chunk}.json.gz"
        entries = [unpacked((prepared / "entries" / f"{i}.json.gz").read_bytes()) for i in ids]
        files[name] = packed(entries)
        records.setdefault(name, {"path": name, "category": "dictionary"})

    search_name = "prepared/word-search.json.gz"
    old_search = unpacked(files[search_name])
    files[search_name] = packed({
        **old_search, "words": core["words"], "wordAliases": core["wordAliases"],
    })
    for kind in ("home", "catalogue", "history", "corpus", "corpus-search", "corpus-index"):
        name = f"prepared/{kind}.json.gz"
        if name in files:
            files[name] = (site / name).read_bytes()
    update_source_links(files)

    previous = manifest["contentVersion"]
    version = re.search(r'<meta name="prepared-data-version" content="([^"]+)"',
                        (site / "index.html").read_text())[1]
    for name in ("index.html", "en/index.html"):
        if previous.encode() not in files[name]:
            raise ValueError(f"{name} has no matching prepared data version")
        files[name] = files[name].replace(previous.encode(), version.encode())

    counts = unpacked(files["prepared/home.json.gz"])["_counts"]
    manifest["counts"] = {**counts, "aliases": len(core["wordAliases"])}
    manifest["sourceRevision"] = source_revision
    manifest["contentVersion"] = version
    for path, record in records.items():
        record.update(size=len(files[path]), sha256=sha256(files[path]))
    manifest["files"] = [records[path] for path in sorted(records)]
    files[MANIFEST] = json.dumps(manifest, ensure_ascii=False, separators=(",", ":")).encode()

    with TemporaryDirectory(dir=ARCHIVE.parent) as workspace:
        archive = Path(workspace) / ARCHIVE.name
        pin = Path(workspace) / PIN.name
        with ZipFile(ARCHIVE) as previous, ZipFile(archive, "w", ZIP_DEFLATED, compresslevel=6) as output:
            for path, data in sorted(files.items()):
                entry = previous.getinfo(path) if path in previous.NameToInfo else path
                output.writestr(entry, data)
        pin.write_text(sha256(archive.read_bytes()) + "\n", encoding="ascii")
        read_snapshot(archive, pin)
        archive.replace(ARCHIVE)
        pin.replace(PIN)
    print(f"Verified {counts['words']} dictionary entries from {source_revision} ({version}).")


if __name__ == "__main__":
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("site", type=Path)
    cli.add_argument("source_revision")
    args = cli.parse_args()
    if not re.fullmatch(r"[0-9a-f]{40}", args.source_revision):
        cli.error("source_revision must be a full Git commit SHA")
    rebuild(args.site, args.source_revision)
