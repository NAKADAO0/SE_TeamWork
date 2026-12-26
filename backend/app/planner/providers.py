"""模型适配层：三种模式实现同一个接口，上层不感知区别。

- OfflineProvider：规则分解，接模型前就能联调，也是现场故障时的降级。
- ReplayProvider：回放固定响应，用于测试修复逻辑和演示兜底。
- HttpProvider：OpenAI 兼容接口，真实调用。
"""
import json
import os
from contextvars import ContextVar
import re
import shutil
import subprocess
from .cli_runner import supervised
import tempfile
import threading
import urllib.error
import urllib.parse
import urllib.request
from typing import Protocol

from . import fields as F
from .models import ProviderError


chat_factory = ContextVar('chat_provider_factory', default=None)


class Provider(Protocol):
    name: str

    def complete(self, messages: list[dict]) -> str: ...


def _env_int(name: str, default: int) -> int:
    """读取正整数环境变量；缺省或非法时回退默认值。"""
    raw = os.environ.get(name, "").strip()
    if not raw:
        return default
    try:
        return max(1, int(raw))
    except ValueError:
        return default


def _extract_payload(messages: list[dict]) -> dict:
    for m in messages:
        if m.get("role") == "user":
            try:
                return json.loads(m["content"])
            except (ValueError, KeyError):
                continue
    return {}


class OfflineProvider:
    """不调模型，用固定规则把每条需求拆成一个实现任务和一个验证任务。

    它的作用是让 4/5/6 在模型接通前就能联调，不是最终形态。
    """

    name = "offline_rule"

    def complete(self, messages: list[dict]) -> str:
        payload = _extract_payload(messages)
        plan = decompose(payload.get("design_spec") or {}, payload.get("workflow_template") or {})
        return json.dumps(plan, ensure_ascii=False)


class ReplayProvider:
    """每次返回同一段文本，用于验证“修复一次后仍失败”的路径。"""

    name = "fixture_replay"

    def __init__(self, text: str):
        self._text = text
        self.calls = 0

    @classmethod
    def from_file(cls, path: str) -> "ReplayProvider":
        with open(path, encoding="utf-8") as f:
            return cls(f.read())

    def complete(self, messages: list[dict]) -> str:
        self.calls += 1
        return self._text


class HttpProvider:
    """OpenAI 兼容的 /chat/completions，只用标准库，避免为演示装依赖。"""

    name = "live_llm"

    def __init__(self, base_url: str, api_key: str, model: str, timeout: int = 120,
                 max_tokens: int | None = None):
        self.base_url = base_url.rstrip("/")
        self.api_key = api_key
        self.model = model
        self.timeout = timeout
        self._usage_local = threading.local()
        # 显式声明输出上限：不传时由服务端默认值决定，长 JSON 容易被静默截断。
        self.max_tokens = max_tokens if max_tokens is not None else _env_int("PM_MAX_TOKENS", 8192)

    @classmethod
    def from_env(cls) -> "Provider":
        provider_name = os.environ.get("LLM_PROVIDER", "").strip().lower()
        if provider_name == "opencode":
            return OpenCodeProvider.from_env()
        if provider_name == "codex":
            return CodexProvider.from_env()
        if provider_name in ("claude", "claude-code"):
            return ClaudeCodeProvider.from_env()
        if provider_name == "agy":
            return AgyProvider.from_env()
        if provider_name not in ("", "deepseek", "openai", "http"):
            raise ProviderError(f"不支持的 LLM_PROVIDER：{provider_name}（可选 deepseek、opencode、agy、claude 或 codex）")
        base = os.environ.get("PM_BASE_URL", "")
        key = os.environ.get("PM_API_KEY", "")
        model = os.environ.get("PM_MODEL", "")
        missing = [n for n, v in (("PM_BASE_URL", base), ("PM_API_KEY", key), ("PM_MODEL", model)) if not v]
        if missing:
            raise ProviderError("缺少环境变量：" + "、".join(missing))
        return cls(base, key, model, timeout=_env_int("PM_TIMEOUT", 180))

    def complete(self, messages: list[dict], *, json_object: bool = False) -> str:
        self._usage_local.value = None
        payload = {"model": self.model, "messages": messages, "temperature": 0.2}
        host = urllib.parse.urlsplit(self.base_url).hostname
        if host in {"api.deepseek.com", "api.xiaomimimo.com"}:
            payload["thinking"] = {"type": "disabled"}
            if json_object:
                payload["response_format"] = {"type": "json_object"}
        if self.max_tokens:
            payload["max_tokens"] = self.max_tokens
        body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        req = urllib.request.Request(
            f"{self.base_url}/chat/completions",
            data=body,
            headers={
                "Content-Type": "application/json",
                "Authorization": f"Bearer {self.api_key}",
            },
            method="POST",
        )
        try:
            with urllib.request.urlopen(req, timeout=self.timeout) as resp:
                data = json.loads(resp.read().decode("utf-8"))
        except urllib.error.HTTPError as e:
            raise ProviderError(f"模型返回 HTTP {e.code}") from e
        except (urllib.error.URLError, TimeoutError, ValueError) as e:
            raise ProviderError(f"模型调用失败：{e}") from e

        usage = data.get('usage')
        if isinstance(usage, dict):
            self._usage_local.value = {k: v for k, v in usage.items()
                                       if k in ('prompt_tokens','completion_tokens','total_tokens')
                                       and isinstance(v,int) and not isinstance(v,bool) and v >= 0}
            details = usage.get('prompt_tokens_details')
            cached = usage.get('prompt_cache_hit_tokens')
            if cached is None and isinstance(details, dict):
                cached = details.get('cached_tokens')
            if type(cached) is int and cached >= 0:
                self._usage_local.value['prompt_cache_hit_tokens'] = cached
        try:
            choice = data["choices"][0]
        except (KeyError, IndexError, TypeError) as e:
            raise ProviderError("模型响应缺少 choices[0]") from e
        if choice.get("finish_reason") == "length":
            # 被截断的 JSON 无法解析；必须报“截断”，不能含糊成“格式无效”。
            raise ProviderError(
                "模型输出被截断（finish_reason=length）：请提高 PM_MAX_TOKENS 或缩短单次产出"
            )
        content = (choice.get("message") or {}).get("content")
        if not isinstance(content, str) or not content.strip():
            raise ProviderError("模型响应缺少 choices[0].message.content")
        return content

    @property
    def last_usage(self):
        """Actual provider counters for this thread's last call; never an estimate."""
        return getattr(self._usage_local, 'value', None)


def resolve_opencode_bin(bin_name: str | None = None) -> str | None:
    """Resolve the local opencode executable path if installed."""
    target = (bin_name or os.environ.get("OPENCODE_BIN", "") or "opencode").strip()
    if not target:
        return None
    if os.path.isabs(target) and os.path.isfile(target):
        return target
    found = shutil.which(target)
    if found:
        return found
    if os.name == "nt":
        for suffix in (".cmd", ".exe"):
            found = shutil.which(target + suffix)
            if found:
                return found
        if target in ("opencode", "opencode.exe"):
            local_app = os.environ.get("LOCALAPPDATA", "")
            if local_app:
                winget_link = os.path.join(local_app, "Microsoft", "WinGet", "Links", "opencode.exe")
                if os.path.isfile(winget_link):
                    return winget_link
                packages_dir = os.path.join(local_app, "Microsoft", "WinGet", "Packages")
                if os.path.isdir(packages_dir):
                    for entry in os.listdir(packages_dir):
                        if entry.startswith("Anomaly.OpenCode"):
                            candidate = os.path.join(packages_dir, entry, "opencode.exe")
                            if os.path.isfile(candidate):
                                return candidate
    return None


def _format_messages_for_opencode(messages: list[dict]) -> str:
    sections: list[str] = [
        "[INSTRUCTION]\nAnswer directly based only on the messages below. Do not invoke any file, shell, or search tools."
    ]
    for msg in messages:
        role = str(msg.get("role") or "user").strip().upper()
        content = str(msg.get("content") or "").strip()
        if content:
            sections.append(f"[{role}]\n{content}")
    return "\n\n".join(sections)


def _extract_opencode_parts(parts: object) -> str:
    if not isinstance(parts, list):
        return ""
    texts: list[str] = []
    for part in parts:
        if not isinstance(part, dict):
            continue
        if part.get("type") == "text" and isinstance(part.get("text"), str):
            texts.append(part["text"])
        elif isinstance(part.get("content"), str) and part.get("type") in (None, "text"):
            texts.append(part["content"])
    return "".join(texts).strip()


def _extract_error_from_opencode_json(raw: str) -> str:
    for line in reversed(raw.splitlines()):
        line = line.strip()
        if not line:
            continue
        try:
            event = json.loads(line)
        except ValueError:
            continue
        if isinstance(event, dict) and event.get("type") == "error":
            err = event.get("error")
            if isinstance(err, dict) and isinstance(err.get("message"), str):
                return err["message"]
    return raw.strip()


def _extract_text_from_opencode_json(raw: str) -> str:
    """Extract assistant text from `opencode run --format json` NDJSON/JSON output."""
    text = raw.strip()
    if not text:
        return ""
    chunks: list[str] = []
    parsed_any = False
    for line in text.splitlines():
        line = line.strip()
        if not line:
            continue
        try:
            event = json.loads(line)
        except ValueError:
            continue
        parsed_any = True
        if not isinstance(event, dict):
            continue
        part = event.get("part")
        if isinstance(part, dict) and part.get("type") == "text" and isinstance(part.get("text"), str):
            chunks.append(part["text"])
            continue
        if event.get("type") == "text" and isinstance(event.get("text"), str):
            chunks.append(event["text"])
            continue
        extracted = _extract_opencode_parts(event.get("parts"))
        if extracted:
            chunks.append(extracted)
    if chunks:
        return "".join(chunks).strip()
    if parsed_any:
        return ""
    return text


_OPENCODE_CLI_LOCK = threading.Lock()


class OpenCodeProvider:
    """本地 OpenCode 适配：支持 `opencode serve` HTTP 接口与 `opencode run` CLI。"""

    name = "opencode"

    def __init__(
        self,
        model: str = "",
        base_url: str = "",
        bin_path: str = "opencode",
        timeout: int = 240,
    ):
        self.model = model.strip()
        self.base_url = base_url.rstrip("/")
        self.bin_path = bin_path.strip() or "opencode"
        self.timeout = timeout

    @classmethod
    def from_env(cls) -> "OpenCodeProvider":
        base_url = os.environ.get("OPENCODE_BASE_URL", "").strip()
        model = (os.environ.get("OPENCODE_MODEL", "") or os.environ.get("PM_MODEL", "")).strip()
        bin_path = os.environ.get("OPENCODE_BIN", "").strip() or "opencode"
        timeout_raw = os.environ.get("OPENCODE_TIMEOUT", "").strip()
        timeout = int(timeout_raw) if timeout_raw.isdigit() and int(timeout_raw) > 0 else 240
        if not base_url and not resolve_opencode_bin(bin_path):
            raise ProviderError("未找到本地 opencode 命令，请先安装 opencode 或设置 OPENCODE_BASE_URL / OPENCODE_BIN")
        return cls(model=model, base_url=base_url, bin_path=bin_path, timeout=timeout)

    def complete(self, messages: list[dict]) -> str:
        prompt = _format_messages_for_opencode(messages)
        if not prompt:
            raise ProviderError("OpenCode 调用消息为空")
        if self.base_url:
            return self._complete_http(prompt)
        return self._complete_cli(prompt)

    def _request_json(self, path: str, payload: dict) -> dict:
        body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        req = urllib.request.Request(
            f"{self.base_url}{path}",
            data=body,
            headers={"Content-Type": "application/json"},
            method="POST",
        )
        try:
            with urllib.request.urlopen(req, timeout=self.timeout) as resp:
                return json.loads(resp.read().decode("utf-8"))
        except urllib.error.HTTPError as e:
            raise ProviderError(f"OpenCode 服务返回 HTTP {e.code}") from e
        except (urllib.error.URLError, TimeoutError, ValueError) as e:
            raise ProviderError(f"OpenCode 服务调用失败：{e}") from e

    def _complete_http(self, prompt: str) -> str:
        session = self._request_json("/session", {})
        session_id = session.get("id") if isinstance(session, dict) else None
        if not session_id:
            raise ProviderError("OpenCode 服务未返回有效的 session id")
        payload: dict = {"parts": [{"type": "text", "text": prompt}]}
        if self.model:
            if "/" in self.model:
                provider_id, model_id = self.model.split("/", 1)
                payload["model"] = {"providerID": provider_id, "modelID": model_id}
            else:
                payload["model"] = self.model
        response = self._request_json(f"/session/{session_id}/message", payload)
        text = _extract_opencode_parts(response.get("parts") if isinstance(response, dict) else None)
        if not text:
            raise ProviderError("OpenCode 服务响应缺少文本内容")
        return text

    def _complete_cli(self, prompt: str) -> str:
        executable = resolve_opencode_bin(self.bin_path)
        if not executable:
            raise ProviderError("未找到本地 opencode 命令，请先安装 opencode 或设置 OPENCODE_BIN")
        cmd = [executable, "run", "--standalone", "--format", "json", "--archived"]
        if self.model:
            cmd.extend(["--model", self.model])
        try:
            with _OPENCODE_CLI_LOCK:
                with tempfile.TemporaryDirectory(prefix="opencode-run-") as workdir:
                    proc = subprocess.run(
                        cmd,
                        input=prompt,
                        text=True,
                        encoding="utf-8",
                        capture_output=True,
                        timeout=self.timeout,
                        cwd=workdir,
                        check=False,
                    )
        except subprocess.TimeoutExpired as e:
            raise ProviderError(f"OpenCode CLI 调用超时（{self.timeout}s）") from e
        except OSError as e:
            raise ProviderError(f"OpenCode CLI 启动失败：{e}") from e
        if proc.returncode != 0:
            err = _extract_error_from_opencode_json(proc.stderr or proc.stdout or "")
            raise ProviderError(f"OpenCode CLI 返回错误（exit {proc.returncode}）：{err[:240]}")
        text = _extract_text_from_opencode_json(proc.stdout or "")
        if not text:
            raise ProviderError("OpenCode CLI 未返回文本内容")
        return text


def resolve_codex_bin(binary=None):
    target = binary or os.getenv("CODEX_BIN")
    if not target or target == "codex":
        target = "codex.exe" if os.name == "nt" else "codex"
    return shutil.which(target)


class CodexProvider:
    """Non-interactive model calls in a disposable read-only workspace."""
    name = "codex"

    def __init__(self, model, bin_path, timeout, effort="low"):
        self.model = model
        self.bin_path = bin_path
        self.timeout = max(30, int(timeout))
        self.effort = effort
        self.last_usage = None

    @classmethod
    def from_env(cls):
        binary = resolve_codex_bin()
        if not binary:
            raise ProviderError("未找到 Codex CLI，请配置 CODEX_BIN")
        return cls(os.getenv("CODEX_MODEL", ""), binary, _env_int("CODEX_TIMEOUT", 480),
                   os.getenv("CODEX_EFFORT", "low"))

    def complete(self, messages, **kwargs):
        self.last_usage = None
        debug_dir = kwargs.get("debug_workspace")
        cmd = [self.bin_path, "exec", "--ephemeral", "--ignore-user-config", "--ignore-rules",
               "--skip-git-repo-check", "--sandbox"]
        env = None
        if debug_dir:
            cmd += ["workspace-write", "--json", "-c", "sandbox_workspace_write.network_access=false",
                    "-c", "sandbox_workspace_write.exclude_tmpdir_env_var=true",
                    "-c", "sandbox_workspace_write.exclude_slash_tmp=true"]
            if os.name == "nt":
                cmd += ["-c", 'windows.sandbox="unelevated"']
            keep = {"PATH", "PATHEXT", "SYSTEMROOT", "WINDIR", "COMSPEC", "TEMP", "TMP",
                    "HOME", "USERPROFILE", "APPDATA", "LOCALAPPDATA", "PROGRAMDATA", "PROGRAMFILES",
                    "PROGRAMFILES(X86)", "CODEX_HOME", "LANG", "SYSTEMDRIVE", "USERNAME"}
            # Transport belongs to the host CLI. Do not pass proxy settings to project commands.
            keep.update({"HTTPS_PROXY", "HTTP_PROXY", "WSS_PROXY", "NO_PROXY"})
            cmd += ["-c", 'shell_environment_policy.exclude=["*PROXY","*proxy"]']
            env = {k: v for k, v in os.environ.items() if k.upper() in keep}
        else:
            cmd += ["read-only", "-c", "features.shell_tool=false"]
        if self.model:
            cmd += ["--model", self.model]
        if self.effort:
            cmd += ["-c", "model_reasoning_effort=" + json.dumps(self.effort)]
        try:
            with tempfile.TemporaryDirectory(prefix="studio-codex-") as cwd:
                output = os.path.join(cwd, "answer.txt")
                prompt = ("\n\n".join(str(m["content"]) for m in messages) if debug_dir
                          else _format_messages_for_opencode(messages))
                proc = supervised(cmd + ["--output-last-message", output, "-"],
                                      input=prompt, cwd=debug_dir or cwd, env=env,
                                      capture_output=True, text=True, encoding="utf-8",
                                      errors="replace", timeout=self.timeout)
                self.debug_commands = []
                if debug_dir:
                    for line in proc.stdout.splitlines():
                        try:
                            event = json.loads(line)
                        except ValueError:
                            continue
                        item = event.get("item") or {}
                        if event.get("type") == "item.completed" and item.get("type") == "command_execution":
                            self.debug_commands.append(dict(exit_code=item.get("exit_code")))
                if proc.returncode or not os.path.isfile(output):
                    error = next((s for s in reversed(proc.stderr.splitlines()) if "ERROR:" in s), "")
                    raise ProviderError(f"Codex CLI 调用失败（{proc.returncode}）{error[:220]}")
                with open(output, encoding="utf-8") as stream:
                    answer = stream.read().strip()
                if not answer:
                    raise ProviderError("Codex CLI 返回空结果")
                return answer
        except subprocess.TimeoutExpired as exc:
            raise ProviderError(f"Codex CLI 调用超时（{self.timeout}s）") from exc
        except OSError as exc:
            raise ProviderError(f"Codex CLI 启动失败：{exc}") from exc


def resolve_claude_bin(bin_name=None):
    target = (bin_name or os.getenv("CLAUDE_BIN") or "claude").strip()
    return shutil.which(target)


class ClaudeCodeProvider:
    """Claude Code print mode with no project access or persisted session."""
    name = "claude"

    def __init__(self, model="", bin_path="claude", timeout=360, effort=""):
        self.model = model.strip()
        self.bin_path = bin_path
        self.timeout = max(30, int(timeout))
        self.effort = effort.strip()
        self.last_usage = None

    @classmethod
    def from_env(cls):
        binary = resolve_claude_bin()
        if not binary:
            raise ProviderError("未找到 Claude Code，请配置 CLAUDE_BIN")
        return cls(os.getenv("CLAUDE_MODEL", ""), binary, _env_int("CLAUDE_TIMEOUT", 360),
                   os.getenv("CLAUDE_EFFORT", ""))

    def complete(self, messages, **kwargs):
        self.last_usage = None
        cmd = [self.bin_path, "-p", "--tools", "", "--no-session-persistence",
               "--strict-mcp-config", "--disable-slash-commands", "--output-format", "json"]
        if self.model:
            cmd += ["--model", self.model]
        if self.effort:
            cmd += ["--effort", self.effort]
        try:
            with tempfile.TemporaryDirectory(prefix="studio-claude-") as cwd:
                result = supervised(cmd, input=_format_messages_for_opencode(messages),
                                        cwd=cwd, capture_output=True, text=True, encoding="utf-8",
                                        errors="replace", timeout=self.timeout, cancel=kwargs.get("cancel"),
                                        env=kwargs.get("cli_env"))
        except subprocess.TimeoutExpired as exc:
            raise ProviderError(f"Claude Code 调用超时（{self.timeout}s）") from exc
        except OSError as exc:
            raise ProviderError(f"Claude Code 启动失败：{exc}") from exc
        try:
            envelope = json.loads(result.stdout)
        except ValueError as exc:
            raise ProviderError(f"Claude Code 未返回有效 JSON，退出码 {result.returncode}") from exc
        if not isinstance(envelope, dict):
            raise ProviderError("Claude Code 响应格式错误")
        text = envelope.get("result")
        if result.returncode or envelope.get("is_error") or not isinstance(text, str) or not text.strip():
            raise ProviderError(f"Claude Code 调用失败（{result.returncode}）：{str(text or '')[:200]}")
        usage = envelope.get("usage") or {}
        if usage:
            self.last_usage = dict(prompt_tokens=usage.get("input_tokens", 0),
                                   completion_tokens=usage.get("output_tokens", 0))
        return text.strip()


def resolve_agy_bin(bin_name: str | None = None) -> str | None:
    """Resolve the local Antigravity (`agy`) executable path if installed."""
    target = (bin_name or os.environ.get("AGY_BIN", "") or "agy").strip()
    if not target:
        return None
    if os.path.isabs(target) and os.path.isfile(target):
        return target
    found = shutil.which(target)
    if found:
        return found
    if os.name == "nt":
        for suffix in (".exe", ".cmd"):
            found = shutil.which(target + suffix)
            if found:
                return found
        candidates = [
            r"E:\GoogleAntiGravity\agy\bin\agy.exe",
            os.path.join(os.environ.get("LOCALAPPDATA", ""), "Programs", "agy", "bin", "agy.exe"),
        ]
        for candidate in candidates:
            if candidate and os.path.isfile(candidate):
                return candidate
    return None


_AGY_CLI_LOCK = threading.Lock()


class AgyProvider:
    """受控的本地 Antigravity CLI (`agy`) 适配：临时空目录隔离、stdin 传参、禁止工具越权。"""

    name = "agy"

    def __init__(
        self,
        model: str = "",
        bin_path: str = "agy",
        timeout: int = 240,
        effort: str = "",
    ):
        self.model = model.strip()
        self.bin_path = bin_path.strip() or "agy"
        self.timeout = max(30, int(timeout))
        self.effort = effort.strip()
        self.last_usage = None

    @classmethod
    def from_env(cls) -> "AgyProvider":
        model = os.environ.get("AGY_MODEL", "").strip()
        bin_path = os.environ.get("AGY_BIN", "").strip() or "agy"
        effort = os.environ.get("AGY_EFFORT", "").strip()
        timeout = _env_int("AGY_TIMEOUT", 240)
        if not resolve_agy_bin(bin_path):
            raise ProviderError("未找到本地 agy 命令，请先安装 Antigravity CLI 或设置 AGY_BIN")
        return cls(model=model, bin_path=bin_path, timeout=timeout, effort=effort)

    def complete(self, messages: list[dict]) -> str:
        self.last_usage = None
        prompt = _format_messages_for_opencode(messages)
        if not prompt:
            raise ProviderError("AGY 调用消息为空")
        executable = resolve_agy_bin(self.bin_path)
        if not executable:
            raise ProviderError("未找到本地 agy 命令，请先安装 Antigravity CLI 或设置 AGY_BIN")
        cmd = [
            executable,
            "--mode",
            "plan",
            "--disable-slash-commands",
            "--output-format",
            "text",
            "--print-timeout",
            f"{self.timeout}s",
        ]
        if self.model:
            cmd.extend(["--model", self.model])
        if self.effort:
            cmd.extend(["--effort", self.effort])
        try:
            with _AGY_CLI_LOCK:
                with tempfile.TemporaryDirectory(prefix="agy-run-") as workdir:
                    proc = subprocess.run(
                        cmd,
                        input=prompt,
                        text=True,
                        encoding="utf-8",
                        errors="replace",
                        capture_output=True,
                        timeout=self.timeout + 15,
                        cwd=workdir,
                        check=False,
                    )
        except subprocess.TimeoutExpired as e:
            raise ProviderError(f"AGY CLI 调用超时（{self.timeout}s）") from e
        except OSError as e:
            raise ProviderError(f"AGY CLI 启动失败：{e}") from e
        if proc.returncode != 0:
            err = (proc.stderr or proc.stdout or "").strip()
            raise ProviderError(f"AGY CLI 返回错误（exit {proc.returncode}）：{err[:240]}")
        text = (proc.stdout or "").strip()
        if not text:
            raise ProviderError("AGY CLI 未返回文本内容")
        return text


def _slug(text: str) -> str:
    return re.sub(r"[^A-Za-z0-9_-]+", "-", str(text)).strip("-") or "REQ"


def decompose(spec: dict, template: dict) -> dict:
    """规则分解。与 PM 的产出一字段对齐，便于替换。"""
    roles = template.get("allowed_roles") or ["backend", "frontend", "qa"]
    impl_role = roles[0]
    ver_role = "qa" if "qa" in roles else roles[-1]

    reqs = F.pick(spec, F.SPEC, "requirements") or []
    modules = F.pick(spec, F.SPEC, "modules") or []

    def as_list(value) -> list:
        if value is None:
            return []
        return value if isinstance(value, list) else [value]

    def modules_of(rid: str) -> list[str]:
        got = []
        for m in modules:
            if rid in as_list(F.pick(m, F.MODULE, "requirement_ids")):
                mid = F.pick(m, F.MODULE, "id")
                if mid:
                    got.append(str(mid))
        return got

    tasks = []
    for req in reqs:
        rid = str(F.pick(req, F.REQ, "id"))
        goal = str(F.pick(req, F.REQ, "goal") or "")
        acc = as_list(F.pick(req, F.REQ, "acceptance"))
        impl_id = f"T-{_slug(rid)}-I"
        ver_id = f"T-{_slug(rid)}-V"
        out_impl = f"O-{_slug(rid)}-I"
        out_ver = f"O-{_slug(rid)}-V"
        mods = modules_of(rid)

        tasks.append({
            F.out(F.TASK, "id"): impl_id,
            F.out(F.TASK, "title"): f"实现 {goal}",
            F.out(F.TASK, "description"): f"按设计规格实现「{goal}」，产出可被调用的实现产物。",
            F.out(F.TASK, "kind"): "implementation",
            F.out(F.TASK, "stage"): "implement",
            F.out(F.TASK, "role"): impl_role,
            F.out(F.TASK, "requirement_ids"): [rid],
            F.out(F.TASK, "module_ids"): mods,
            F.out(F.TASK, "design_refs"): [],
            F.out(F.TASK, "inputs"): [],
            F.out(F.TASK, "outputs"): [{
                F.out(F.OUTPUT_REF, "id"): out_impl,
                F.out(F.OUTPUT_REF, "type"): "implementation",
                F.out(F.OUTPUT_REF, "description"): f"{goal} 的实现产物",
            }],
            F.out(F.TASK, "acceptance"): acc or [f"{goal} 可被调用"],
            F.out(F.TASK, "depends_on"): [],
            F.out(F.TASK, "priority"): 1,
            F.out(F.TASK, "estimated_effort"): {
                F.out(F.EFFORT, "value"): 8,
                F.out(F.EFFORT, "unit"): "人时",
                F.out(F.EFFORT, "basis"): "按单条需求的实现工作量粗估",
            },
        })
        tasks.append({
            F.out(F.TASK, "id"): ver_id,
            F.out(F.TASK, "title"): f"验证 {goal}",
            F.out(F.TASK, "description"): f"对「{goal}」按验收条件执行验证并给出结论。",
            F.out(F.TASK, "kind"): "verification",
            F.out(F.TASK, "stage"): "verify",
            F.out(F.TASK, "role"): ver_role,
            F.out(F.TASK, "requirement_ids"): [rid],
            F.out(F.TASK, "module_ids"): mods,
            F.out(F.TASK, "design_refs"): [],
            F.out(F.TASK, "inputs"): [{
                F.out(F.INPUT_REF, "source"): "task_output",
                F.out(F.INPUT_REF, "ref"): f"{impl_id}/{out_impl}",
                F.out(F.INPUT_REF, "type"): "implementation",
            }],
            F.out(F.TASK, "outputs"): [{
                F.out(F.OUTPUT_REF, "id"): out_ver,
                F.out(F.OUTPUT_REF, "type"): "verification_report",
                F.out(F.OUTPUT_REF, "description"): f"{goal} 的验证报告",
            }],
            F.out(F.TASK, "acceptance"): acc or [f"{goal} 的验证结果符合预期"],
            F.out(F.TASK, "depends_on"): [
                {F.out(F.DEPEND, "task_id"): impl_id,
                 F.out(F.DEPEND, "reason"): "需要实现产物才能验证"}
            ],
            F.out(F.TASK, "priority"): 2,
            F.out(F.TASK, "estimated_effort"): {
                F.out(F.EFFORT, "value"): 4,
                F.out(F.EFFORT, "unit"): "人时",
                F.out(F.EFFORT, "basis"): "按单条需求的验证工作量粗估",
            },
        })

    return {
        F.out(F.PLAN, "tasks"): tasks,
        F.out(F.PLAN, "assumptions"): [],
        F.out(F.PLAN, "clarifications"): [],
    }
