"""Obsidian context packs: send only the relevant sections, within a budget."""
import re
from pathlib import Path

HEADING = re.compile(r"^#{1,6}\s", re.M)
LINK = re.compile(r"\[\[([^\]|#]+)")


def _sections(text):
    starts = [0] + [m.start() for m in HEADING.finditer(text) if m.start()]
    return [text[a:b].strip() for a, b in zip(starts, starts[1:] + [len(text)])
            if text[a:b].strip()]


def build_pack(vault, notes, query="", max_tokens=1500, follow_links=True):
    """Pack sections of the named notes (and notes they link to, one hop).

    Tokens are estimated as characters / 4. Returns {"text", "sources",
    "missing", "est_tokens"}. Paths outside the vault are refused.
    """
    root = Path(vault).expanduser().resolve()

    def resolve(name):
        rel = name.strip() if name.strip().endswith(".md") else name.strip() + ".md"
        path = (root / rel).resolve()
        if root not in path.parents:
            return None
        if path.is_file():
            return path
        if "/" not in rel:      # Obsidian links are usually bare file names
            for hit in sorted(root.rglob("*.md")):
                if hit.name == rel and root in hit.resolve().parents:
                    return hit.resolve()
        return None

    queue, seen, missing, found = [(n, 0) for n in notes], set(), [], []
    while queue:
        name, hop = queue.pop(0)
        path = resolve(name)
        if path is None:
            if hop == 0:
                missing.append(name)
            continue
        if path in seen:
            continue
        seen.add(path)
        text = path.read_text(encoding="utf-8", errors="replace")
        if follow_links and hop == 0:
            queue += [(link, 1) for link in LINK.findall(text)]
        for i, section in enumerate(_sections(text)):
            found.append((hop, path.relative_to(root).as_posix(), i, section))

    words = {w for w in re.findall(r"\w{3,}", query.lower())}

    def rank(item):
        hop, rel, i, section = item
        low = section.lower()
        return (-sum(w in low for w in words), hop, rel, i)

    budget, parts, sources = max_tokens * 4, [], []
    for hop, rel, i, section in sorted(found, key=rank):
        if words and hop and not any(w in section.lower() for w in words):
            continue    # linked notes only contribute matching sections
        block = "[%s]\n%s" % (rel, section)
        if len(block) + 2 > budget:
            continue
        budget -= len(block) + 2
        parts.append(block)
        if rel not in sources:
            sources.append(rel)
    text = "\n\n".join(parts)
    return {"text": text, "sources": sources, "missing": missing,
            "est_tokens": len(text) // 4}
