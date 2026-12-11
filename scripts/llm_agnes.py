"""Agnes LLM 通道（仅 --llm 时加载；OpenAI 兼容端点，标准库 urllib）。

合规约束（验收 C-D4，用户指定）：
- 端点/凭据一律来自用户级环境变量 AGNES_BASE_URL / AGNES_API_KEY（默认 apihub.agnes-ai.com）；
- 密钥不落盘、不进日志（日志侧打码）；对 apihub.agnes-ai.com 走 NO_PROXY 直连；
- 无凭据 → 抛出 LLMUnavailable，主路径 fail-closed 判「无法判定」。
"""
import json
import os
import re
import time
import urllib.error
import urllib.request

DEFAULT_BASE_URL = "https://apihub.agnes-ai.com"
DEFAULT_MODEL = "agnes-3.0-flash"
NO_PROXY_TARGETS = ("apihub.agnes-ai.com",)
# v1.1.0：网络意外自动重试——指数退避，仅对瞬时网络/5xx 错误，凭据/4xx 不重试
MAX_RETRIES = 3
RETRY_BASE_DELAY = 0.5
RETRYABLE_HTTP = frozenset((408, 425, 429, 500, 502, 503, 504))


class LLMUnavailable(RuntimeError):
    pass


def mask(key):
    """日志用打码，绝不回显完整密钥。"""
    if not key:
        return "<unset>"
    return key[:4] + "***" + key[-2:] if len(key) > 8 else "***"


def agnes_available():
    return bool(os.environ.get("AGNES_API_KEY")) and bool(
        os.environ.get("AGNES_BASE_URL", DEFAULT_BASE_URL))


def chat(messages, model=None, temperature=0.0, timeout=60):
    """OpenAI 兼容 /chat/completions；agnes 域走 NO_PROXY 直连。"""
    api_key = os.environ.get("AGNES_API_KEY")
    base_url = os.environ.get("AGNES_BASE_URL", DEFAULT_BASE_URL).rstrip("/")
    if not api_key:
        raise LLMUnavailable(
            "AGNES_API_KEY 未设置（用户级环境变量）→ LLM 判分 fail-closed「无法判定」")
    body = json.dumps({"model": model or DEFAULT_MODEL,
                      "messages": messages,
                      "temperature": temperature}).encode("utf-8")
    req = urllib.request.Request(
        base_url + "/v1/chat/completions", data=body,
        headers={"Content-Type": "application/json",
                 "Authorization": "Bearer " + api_key},
        method="POST")
    opener = None
    if any(t in base_url for t in NO_PROXY_TARGETS):
        opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))

    def _is_retryable(exc):
        if isinstance(exc, urllib.error.HTTPError):
            return exc.code in RETRYABLE_HTTP
        if isinstance(exc, (urllib.error.URLError, TimeoutError, ConnectionError)):
            return True
        return False

    last = None
    for attempt in range(MAX_RETRIES):
        try:
            if opener is not None:
                with opener.open(req, timeout=timeout) as resp:
                    data = json.loads(resp.read().decode("utf-8"))
            else:
                with urllib.request.urlopen(req, timeout=timeout) as resp:
                    data = json.loads(resp.read().decode("utf-8"))
            return data["choices"][0]["message"]["content"]
        except LLMUnavailable:
            raise  # 凭据/认证类不重试
        except urllib.error.HTTPError as e:
            last = e
            if not _is_retryable(e) or e.code in (401, 403):
                raise LLMUnavailable(
                    "Agnes HTTP %s（认证/参数错误，不重试；key=%s 未落盘）"
                    % (e.code, mask(api_key)))
        except Exception as e:  # noqa: BLE001 - 网络层兜底
            last = e
            if not _is_retryable(e):
                raise LLMUnavailable("Agnes 调用失败（不可重试）: %s（key=%s 未落盘）"
                                     % (e, mask(api_key)))
        if attempt < MAX_RETRIES - 1:
            time.sleep(RETRY_BASE_DELAY * (2 ** attempt))
    raise LLMUnavailable(
        "Agnes 调用失败：重试 %d 次仍不可用: %s（key=%s 未落盘）"
        % (MAX_RETRIES, last, mask(api_key)))


def parse_score(raw):
    m = re.search(r'"?score"?\s*[:=]\s*([01](?:\.\d+)?)', raw)
    return float(m.group(1)) if m else 0.0


def judge_score(question, answer, ground_truth, rubric, model=None, seed=None):
    """LLM judge：固定 rubric + 温度 0（seed 记录在报告口径），返回 [0,1]。"""
    if not rubric:
        raise ValueError("llm-judge 缺 rubric → 打分不可复现，fail-closed「无法判定」")
    sys_msg = ("你是评分裁判。按 rubric 打分，只输出 JSON {\"score\": 0..1}。\n"
               "rubric: %s\n（seed=%s 记入报告，供复现口径）" % (rubric, seed))
    user_msg = "问题: %s\n模型答案: %s\n参考答案: %s" % (question, answer, ground_truth)
    raw = chat([{"role": "system", "content": sys_msg},
                {"role": "user", "content": user_msg}], model=model)
    return parse_score(raw)
