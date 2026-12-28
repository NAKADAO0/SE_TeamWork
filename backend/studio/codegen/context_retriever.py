"""Bounded disk context; sizes are conservative estimates, never fake token usage."""
import ast
import copy
import json
import re
from pathlib import Path, PurePosixPath
from ..sandbox import resolve_file


_CS_TYPE_RE = re.compile(
    r'^(?:(?:public|internal|protected|private|static|abstract|sealed|partial)\s+)*'
    r'(?:class|interface|enum|struct|delegate)\b'
)
_CS_MEMBER_RE = re.compile(
    r'^(?:(?:public|internal|protected|private|static|virtual|override|abstract|readonly|const|new|async|extern)\s+)*'
    r'[A-Za-z_][\w.<>,\[\]\s\?]*\s+[A-Za-z_]\w*\s*(?:\(|{|=>|=|;)'
)
_STOP_TOKENS = {
    'src', 'app', 'tests', 'test', 'cs', 'py', 'service', 'services', 'models', 'model',
    'contracts', 'contract', 'core', 'main', 'program', 'designer', 'form', 'utils', 'helper',
}


def extract_csharp_signatures(text, *, include_members=True):
    """Extract namespace, type declarations, and optionally public/internal member signatures from C#."""
    out = []
    seen = set()
    brace_depth = 0
    ns_depth = None
    type_depth = None

    for raw in str(text or '').splitlines():
        stripped = raw.strip()
        if not stripped or stripped.startswith('//') or stripped.startswith('///'):
            brace_depth += raw.count('{') - raw.count('}')
            continue

        line = stripped.split('//')[0].strip()
        if not line:
            brace_depth += raw.count('{') - raw.count('}')
            continue

        opens = line.count('{')
        closes = line.count('}')

        is_ns = line.startswith('namespace ')
        is_type = bool(_CS_TYPE_RE.match(line))

        if is_ns:
            header = line.rstrip('{').strip()
            if header not in seen:
                out.append(header)
                seen.add(header)
            ns_depth = brace_depth + (opens - closes if opens > closes else 1)
        elif is_type:
            header = line.split('{')[0].strip()
            if header not in seen:
                out.append(header)
                seen.add(header)
            type_depth = brace_depth + (opens - closes if opens > closes else 1)
        elif include_members and type_depth is not None and brace_depth <= type_depth + 1:
            if line.startswith(('public ', 'internal ')) or (
                _CS_MEMBER_RE.match(line) and not line.startswith(('if ', 'for ', 'foreach ', 'while ', 'switch ', 'return ', 'var ', 'private '))
            ):
                sig = line.split('{')[0].split('=>')[0].strip()
                if sig and len(sig) <= 220 and not sig.endswith(('else', 'do', 'try', 'finally')):
                    member_line = '    ' + sig
                    if member_line not in seen:
                        out.append(member_line)
                        seen.add(member_line)

        brace_depth = max(0, brace_depth + opens - closes)
        if type_depth is not None and brace_depth < type_depth:
            type_depth = None
        if ns_depth is not None and brace_depth < ns_depth:
            ns_depth = None

    return '\n'.join(out)


def retrieve_scoped_signatures(root, scope_paths, allowed_files=None, *, max_chars=14000):
    """Build bounded C# signature summary prioritizing contracts, current module dir, and allowed files."""
    allowed_set = {str(p).replace('\\', '/') for p in (allowed_files or []) if p}
    allowed_dirs = {
        str(PurePosixPath(p).parent)
        for p in allowed_set
        if '/' in p and str(PurePosixPath(p).parent) not in ('.', '')
    }

    priority_paths = []
    secondary_paths = []
    for name in dict.fromkeys(scope_paths or []):
        norm = str(name).replace('\\', '/')
        if not norm.endswith('.cs'):
            continue
        parent = str(PurePosixPath(norm).parent)
        low = norm.lower()
        if norm in allowed_set or 'contract' in low or parent in allowed_dirs or parent.endswith('/Core') or parent.endswith('/core'):
            priority_paths.append(name)
        else:
            secondary_paths.append(name)

    chunks = []
    used = 0
    seen_lines = set()

    def append_file(name, include_members):
        nonlocal used
        path = resolve_file(root, name)
        if not path.is_file():
            return True
        raw_text = path.read_text(encoding='utf8', errors='replace')[:120000]
        sig_text = extract_csharp_signatures(raw_text, include_members=include_members)
        if not sig_text:
            return True
        lines = []
        for line in sig_text.splitlines():
            if line in seen_lines and line.startswith('namespace '):
                continue
            seen_lines.add(line)
            lines.append(line)
        block = f"// {name}\n" + '\n'.join(lines)
        if used + len(block) + 1 > max_chars:
            rem = max_chars - used - 1
            if rem > 120:
                chunks.append(block[:rem])
                used += rem + 1
            return False
        chunks.append(block)
        used += len(block) + 1
        return True

    for name in priority_paths:
        if not append_file(name, True):
            return '\n'.join(chunks)

    for name in secondary_paths:
        # Other modules only expose type + top-level public member headers unless budget is tight
        include_members = not str(name).endswith('Designer.cs') and used < max_chars * 0.75
        if not append_file(name, include_members):
            break

    return '\n'.join(chunks)


def _domain_tokens(task, allowed_files):
    tokens = set()
    parts = list(allowed_files or [])
    if isinstance(task, dict):
        parts.extend([
            task.get('id', ''),
            task.get('title', ''),
            task.get('description', ''),
            *(task.get('target_files') or []),
            *(task.get('test_files') or []),
        ])
    for part in parts:
        text = str(part or '')
        for piece in re.findall(r'[A-Za-z]{3,}', text):
            low = piece.lower()
            for suffix in ('service', 'controller', 'repository', 'handler', 'manager', 'model', 'models'):
                if low.endswith(suffix) and len(low) > len(suffix) + 1:
                    low = low[: -len(suffix)]
            if low and low not in _STOP_TOKENS:
                tokens.add(low)
    return tokens


def compact_design_for_task(design, task=None, allowed_files=None, *, threshold_chars=12000):
    """Trim large blueprints to the subset relevant to the active task while preserving structure."""
    if not isinstance(design, dict):
        return design
    raw_len = len(json.dumps(design, ensure_ascii=False))
    if raw_len <= threshold_chars:
        return design

    allowed_list = [str(p).replace('\\', '/') for p in (allowed_files or (task or {}).get('allowed_files') or []) if p]
    allowed_set = set(allowed_list)
    tokens = _domain_tokens(task, allowed_list)

    compacted = copy.deepcopy(design)
    is_ui_task = any(
        p.lower().endswith(('.html', '.css', '.js', '.jsx', '.ts', '.tsx', '.Designer.cs'.lower(), 'form.cs', 'ui.cs'))
        or '/ui/' in p.lower() or '/forms/' in p.lower()
        for p in allowed_list
    )
    if not is_ui_task and compacted.get('ui_acceptance'):
        if len(json.dumps(compacted['ui_acceptance'], ensure_ascii=False)) > 600:
            compacted['ui_acceptance'] = '后端/契约任务：严格遵守统一中文错误提示与契约包装，UI 细节由前端泳道落实。'

    if isinstance(compacted.get('repo_layout'), list):
        layout = []
        for item in compacted['repo_layout']:
            if not isinstance(item, dict):
                layout.append(item)
                continue
            path = str(item.get('path') or '').replace('\\', '/')
            if path in allowed_set or item.get('role') in ('contract', 'scaffold'):
                layout.append(item)
            else:
                layout.append({'path': item.get('path'), 'role': item.get('role')})
        compacted['repo_layout'] = layout

    for section in ('api_contracts', 'db_ddl', 'smoke_scenarios', 'modules', 'entities', 'interfaces'):
        if design.get("design_version") == 3 and section in ("db_ddl", "api_contracts"):
            continue
        if section == "smoke_scenarios" and any(r.get("test_id") for r in compacted.get(section, [])):
            continue
        items = compacted.get(section)
        if not isinstance(items, list) or len(items) <= 6:
            continue
        matched = []
        core_items = []
        for item in items:
            blob = json.dumps(item, ensure_ascii=False).lower()
            if any(t in blob for t in tokens):
                matched.append(item)
            elif any(k in blob for k in ('contract', 'health', 'audit', 'session', 'idempot', 'iam', 'auth', 'core')):
                core_items.append(item)
        if matched:
            chosen = matched[:10] + [x for x in core_items[:4] if x not in matched[:10]]
        else:
            chosen = items[:6]
        compacted[section] = chosen

    return compacted


def retrieve(root, scope_paths, token_budget=4000, priority_paths=None):
    budget = max(256, min(int(token_budget), 16000))
    ordered = list(dict.fromkeys(list(priority_paths or []) + list(scope_paths or [])))
    files, remaining = [], budget
    for name in ordered:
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
            elif path.suffix == '.cs':
                sigs = extract_csharp_signatures(text, include_members=True)
                if sigs:
                    text = sigs
            text = text.encode('utf8')[:remaining].decode('utf8', errors='ignore')
        used = len(text.encode('utf8'))
        files.append(dict(path=name, content=text, truncated=truncated, token_estimate=used))
        remaining -= used
        if remaining <= 0:
            break
    return dict(context_files=files, token_usage=None, token_estimate=budget-remaining,
                token_budget=budget, tokenizer='utf8-byte-upper-bound')
