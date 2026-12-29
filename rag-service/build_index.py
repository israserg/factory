"""Copy the Odoo modules in scope to source/ and embed them. Usage: python build_index.py <odoo addons dir>"""
import ast
import json
import pathlib
import shutil
import sys

import numpy as np
from fastembed import TextEmbedding

from chunking import split

MODEL = "BAAI/bge-small-en-v1.5"
ROOT_MODULE = "stock"                  # what stockpulse builds on
FRAMEWORK = {"base", "web", "mail"}    # large and rarely relevant: left out

addons, here = pathlib.Path(sys.argv[1]), pathlib.Path(__file__).parent


def closure(name, seen):
    if name not in seen:
        seen.add(name)
        for dep in ast.literal_eval((addons / name / "__manifest__.py").read_text()).get("depends", []):
            closure(dep, seen)
    return seen


modules = sorted(closure(ROOT_MODULE, set()) - FRAMEWORK)
chunks = []
for module in modules:
    for file in sorted((addons / module).rglob("*")):
        rel = file.relative_to(addons)
        if file.suffix not in (".py", ".js", ".xml") or {"i18n", "lib", "tests"} & set(rel.parts) or not file.is_file():
            continue
        target = here / "source" / rel
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(file, target)
        path = rel.as_posix()
        chunks += [(path, line, text) for line, text in split(path, file.read_text(errors="ignore"))]

print(f"{len(modules)} modules, {len(chunks)} chunks to embed", flush=True)
model = TextEmbedding(MODEL, cache_dir=str(here / "models"), threads=4)
vectors = []
for i in range(0, len(chunks), 500):
    batch = [f"# {path}\n{text}" for path, _, text in chunks[i:i + 500]]
    vectors += list(model.embed(batch, batch_size=4))
    print(f"{len(vectors)}/{len(chunks)}", flush=True)
matrix = np.array(vectors, dtype=np.float32)
np.save(here / "vectors.npy", matrix / np.linalg.norm(matrix, axis=1, keepdims=True))
(here / "chunks.json").write_text(json.dumps(chunks))
