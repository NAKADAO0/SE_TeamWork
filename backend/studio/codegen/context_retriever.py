"""Bounded disk context; sizes are conservative estimates, never fake token usage."""
import ast
from pathlib import Path
from ..sandbox import resolve_file


def retrieve(root, scope_paths, token_budget=4000):
    budget = max(256, min(int(token_budget), 16000))
    files, remaining = [], budget
    for name in dict.fromkeys(scope_paths):
        path = resolve_file(root, name)
        if not path.is_file():
            continue
        text = path.read_text(encoding='utf8', errors='replace')[:200000]
        # One token per UTF-8 byte is a conservative bound, not a tokenizer measurement.
        used = len(text.encode('utf8'))
        truncated = used > remaining
        if truncated:
            if path.suffix == '.py':
                try:
                    tree = ast.parse(text)
                    text = '\n'.join(ast.unparse(n).split('\n')[0] for n in ast.walk(tree) if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)))
                except SyntaxError:
                    pass
            text = text.encode('utf8')[:remaining].decode('utf8', errors='ignore')
        used = len(text.encode('utf8'))
        files.append(dict(path=name, content=text, truncated=truncated, token_estimate=used))
        remaining -= used
        if remaining <= 0:
            break
    return dict(context_files=files, token_usage=None, token_estimate=budget-remaining,
                token_budget=budget, tokenizer='utf8-byte-upper-bound')
