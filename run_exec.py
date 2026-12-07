"""
run_exec.py
===========
Kịch bản chạy đánh giá Benchmark ExecRepoBench với Hệ thống Multi-Agent Code Generation.
Vận hành ĐẦY ĐỦ quy trình Multi-Agent (Planner -> Coder -> Tester -> Sandbox Compiler -> Reviewer Self-Correction).

Mục tiêu hệ thống:
  - Tìm và cache repository gốc từ GitHub, đối chiếu file/context với record dataset.
  - Bỏ qua task nếu không truy xuất được repository gốc.
  - Đóng băng danh sách task trong manifest dùng chung giữa các chế độ chạy.
  - Tái sử dụng cache cho các task cùng repo và tạm dừng GitHub Search sau HTTP 429.
  - Đưa cây thư mục repository và tests gốc vào workspace của task.
  - Coder hoàn thiện tệp mã nguồn mục tiêu để tích hợp trơn tru với các module khác trong repo.
  - Tester Agent sinh mã kiểm thử (Test Harness) đa tệp để kiểm tra chức năng.
  - Sandbox thực thi kiểm thử và biên dịch trên Compiler thật (Python).
  - Reviewer Agent thẩm định lỗi và tự sửa lỗi qua các chu trình Self-Correction.
  - Đánh giá trên Benchmark:
      1. Pass@1: Đo lường tỷ lệ mẫu vượt qua toàn bộ unit test của repository trên Compiler thật.
      2. Edit Similarity (ES): Điểm tương đồng chỉnh sửa ký tự giữa Middle Code sinh ra và Groundtruth.
"""

import os
import sys
import io
import json
import time
import re
import hashlib
import tempfile
import shutil
import stat
import subprocess
import asyncio
import argparse
from typing import Dict, Any, List, Optional, Tuple
from urllib.error import HTTPError, URLError
from urllib.parse import quote, urlencode
from urllib.request import Request, urlopen

# Đảm bảo in tiếng Việt trên console Windows không bị UnicodeEncodeError
if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8")
if hasattr(sys.stderr, "reconfigure"):
    sys.stderr.reconfigure(encoding="utf-8")

# Đảm bảo thư mục gốc dự án được nạp vào sys.path
PROJECT_ROOT = os.path.abspath(os.path.dirname(__file__))
if PROJECT_ROOT not in sys.path:
    sys.path.insert(0, PROJECT_ROOT)

from multi_agent_system.coordinator import MultiAgentCoordinator
from multi_agent_system import config

DEFAULT_SYSTEM_MODE = "planner-coder-tester-reviewer-tools"
SYSTEM_MODES = {
    "coder": {
        "enabled_agents": ["coder"],
        "reviewer_tools": False,
        "reviewer_skills": False,
    },
    "planner-coder": {
        "enabled_agents": ["planner", "coder"],
        "reviewer_tools": False,
        "reviewer_skills": False,
    },
    "planner-coder-tester-reviewer": {
        "enabled_agents": ["planner", "coder", "tester", "reviewer"],
        "reviewer_tools": False,
        "reviewer_skills": False,
    },
    "planner-coder-tester-reviewer-tools": {
        "enabled_agents": ["planner", "coder", "tester", "reviewer"],
        "reviewer_tools": True,
        "reviewer_skills": True,
    },
}

DEFAULT_DATASET_PATH = os.path.join(
    PROJECT_ROOT, "multi_agent_system", "datasets", "benchmarks_data", "ExecRepoBench", "test.jsonl"
)
REPO_SOURCE_TIMEOUT_SECONDS = 300.0
TASK_PLAN_VERSION = 1


def compute_edit_similarity(pred: str, gt: str) -> float:
    """
    Tính Edit Similarity (ES) theo tỷ lệ phần trăm (0.0 đến 100.0).
    Sử dụng fuzzywuzzy nếu có, hoặc difflib.SequenceMatcher tiêu chuẩn.
    """
    p = pred.strip()
    g = gt.strip()
    if not p and not g:
        return 100.0
    if not p or not g:
        return 0.0
    try:
        from fuzzywuzzy import fuzz
        return float(fuzz.ratio(p, g))
    except Exception:
        import difflib
        return round(difflib.SequenceMatcher(None, p, g).ratio() * 100.0, 2)


def extract_middle_code(
    full_content: str,
    prefix_code: str,
    suffix_code: str,
    marker: str = "# <COMPLETION_POINT_TODO>"
) -> str:
    """
    Trích xuất đoạn mã được điền vào giữa prefix_code và suffix_code.
    """
    if not full_content:
        return ""

    cleaned = full_content.strip()
    if cleaned.startswith("```"):
        lines = cleaned.splitlines()
        if len(lines) >= 2 and lines[-1].strip() == "```":
            cleaned = "\n".join(lines[1:-1]).strip()

    if prefix_code and cleaned.startswith(prefix_code):
        rem = cleaned[len(prefix_code):]
        if suffix_code and rem.endswith(suffix_code):
            return rem[:-len(suffix_code)].strip()
        return rem.strip()

    if marker in cleaned:
        parts = cleaned.split(marker)
        if len(parts) > 1:
            return parts[1].splitlines()[0].strip()

    prefix_lines = set(l.strip() for l in prefix_code.splitlines() if l.strip())
    suffix_lines = set(l.strip() for l in suffix_code.splitlines() if l.strip())
    new_lines = []
    for line in cleaned.splitlines():
        ls = line.strip()
        if ls and ls not in prefix_lines and ls not in suffix_lines and not ls.startswith("# <COMPLETION"):
            new_lines.append(line)

    if new_lines:
        return "\n".join(new_lines).strip()

    return cleaned


def parse_arguments():
    parser = argparse.ArgumentParser(
        description="Chạy Benchmark ExecRepoBench với Hệ thống Multi-Agent Code Generation trên Compiler thật"
    )
    parser.add_argument(
        "--mode",
        choices=SYSTEM_MODES,
        default=DEFAULT_SYSTEM_MODE,
        help=f"Chế độ tác tử (mặc định: {DEFAULT_SYSTEM_MODE})"
    )
    parser.add_argument(
        "--dataset-path",
        type=str,
        default=DEFAULT_DATASET_PATH,
        help=f"Đường dẫn tới tệp test.jsonl của ExecRepoBench (mặc định: {DEFAULT_DATASET_PATH})"
    )
    parser.add_argument(
        "--cycles", "-c",
        type=int,
        default=config.MAX_SELF_CORRECTION_CYCLES,
        help=f"Số vòng lặp tự sửa lỗi tối đa (mặc định: {config.MAX_SELF_CORRECTION_CYCLES})"
    )
    parser.add_argument(
        "--docker",
        action="store_true",
        default=config.SANDBOX_USE_DOCKER,
        help="Kích hoạt Sandbox bằng Docker Container thay vì Local Subprocess"
    )
    parser.add_argument(
        "--share-mem",
        action=argparse.BooleanOptionalAction,
        default=config.ENABLE_SHARED_MEMORY,
        help="Bật/Tắt tính năng chia sẻ bộ nhớ (Shared Memory) giữa các Agent"
    )
    parser.add_argument(
        "--output-dir", "-o",
        type=str,
        default=os.path.join(PROJECT_ROOT, "benchmark_output", "ExecRepoBench"),
        help="Thư mục lưu kết quả và workspace sinh mã"
    )
    parser.add_argument(
        "--limit", "-n",
        type=int,
        default=0,
        help="Số lượng mẫu benchmark cần chạy (0 hoặc số âm: chạy toàn bộ, mặc định: 5)"
    )
    parser.add_argument(
        "--start-idx",
        type=int,
        default=0,
        help="Vị trí bắt đầu duyệt mẫu trong dataset (mặc định: 0)"
    )
    parser.add_argument(
        "--sample-idx",
        type=int,
        default=None,
        help="Chỉ định chạy chính xác một chỉ số mẫu cụ thể (bỏ qua các mẫu khác)"
    )
    parser.add_argument(
        "--repo",
        type=str,
        default=None,
        help="Lọc chỉ chạy các bài toán thuộc một repository cụ thể (ví dụ: Chronyk)"
    )
    parser.add_argument(
        "--fill-type",
        type=str,
        default=None,
        help="Lọc theo kiểu bài toán điền mã (ví dụ: 'Random Single-line Completion')"
    )
    parser.add_argument(
        "--save-results",
        type=str,
        default=None,
        help="Đường dẫn tệp jsonl lưu kết quả đánh giá (mặc định: <output-dir>/results_exec.jsonl)"
    )
    parser.add_argument(
        "--keep-workspace",
        action="store_true",
        default=False,
        help="Giữ lại workspace sau mỗi task (mặc định: xóa để tiết kiệm dung lượng)"
    )
    parser.add_argument(
        "--repo-cache-dir",
        type=str,
        default=None,
        help="Thư mục cache các repository gốc (mặc định: <output-dir>/.repo_cache)"
    )
    parser.add_argument(
        "--task-plan",
        type=str,
        default=None,
        help="Manifest task dùng chung giữa các chế độ (mặc định: <output-dir>/exec_repo_bench_task_plan.json)"
    )
    parser.add_argument(
        "--refresh-task-plan",
        action="store_true",
        default=False,
        help="Tạo lại manifest; chỉ bật ở lần chạy đầu của một bộ so sánh mới"
    )
    parser.add_argument(
        "--retry-rate-limited",
        action="store_true",
        default=False,
        help="Thử tải lại các task bị skip do HTTP 429 / timeout trong task plan hiện có mà không làm mất cache đã tải"
    )
    parser.add_argument(
        "--prepare-only",
        action="store_true",
        default=False,
        help="Chỉ chuẩn bị cache repository và task plan dùng chung, chưa chạy benchmark LLM"
    )
    return parser.parse_args()


class RepositorySourceError(RuntimeError):
    """Lỗi tìm kiếm, xác minh hoặc tải repository gốc."""


class RepositoryUnavailableError(RepositorySourceError):
    """GitHub search không tìm được một repository duy nhất phù hợp."""


class RepositoryTaskMismatchError(RepositorySourceError):
    """Repository đã có nhưng file target của task không khớp snapshot."""


class RepositorySourceTimeoutError(RepositorySourceError):
    """Quá thời gian tổng cho việc tìm và tải repository."""


class GitHubRateLimitError(RepositorySourceError):
    """GitHub API đang tạm giới hạn các request tìm kiếm."""


class TaskPlanInvalidatedError(RuntimeError):
    """Repository thay đổi hoặc không còn dùng được sau khi đã đóng băng task plan."""


_GITHUB_API_COOLDOWN_UNTIL = 0.0
_GITHUB_LAST_SEARCH_AT = 0.0


def _github_token() -> str:
    return (
        os.environ.get("GITHUB_TOKEN", "").strip()
        or os.environ.get("GH_TOKEN", "").strip()
    )


def _github_headers(accept_json: bool = False) -> Dict[str, str]:
    headers = {"User-Agent": "ExecRepoBench-runner"}
    if accept_json:
        headers["Accept"] = "application/vnd.github+json"
    token = _github_token()
    if token:
        headers["Authorization"] = f"Bearer {token}"
    return headers


def _request_timeout(deadline: float, maximum: float) -> float:
    remaining = deadline - time.monotonic()
    if remaining <= 0:
        raise RepositorySourceTimeoutError(
            f"Vượt quá timeout {REPO_SOURCE_TIMEOUT_SECONDS:.0f} giây khi lấy repository."
        )
    return min(maximum, remaining)


def _normalize_repo_path(repo_name: str, raw_path: str) -> str:
    path = str(raw_path).replace("\\", "/").lstrip("/")
    repo_prefix = repo_name.strip("/\\") + "/"
    if path.startswith(repo_prefix):
        path = path[len(repo_prefix):]

    clean_path = os.path.normpath(path.replace("/", os.sep))
    if (
        not clean_path
        or clean_path == "."
        or os.path.isabs(clean_path)
        or os.path.splitdrive(clean_path)[0]
        or clean_path == os.pardir
        or clean_path.startswith(os.pardir + os.sep)
    ):
        raise RepositorySourceError(f"Đường dẫn file không hợp lệ trong dataset: {raw_path}")
    return clean_path


def _normalize_source_text(content: str) -> str:
    return content.replace("\r\n", "\n").replace("\r", "\n")


def _expected_repository_files(
    sample: Dict[str, Any],
    target_file: str
) -> Dict[str, str]:
    repo_name = str(sample.get("repo_name", "repo"))
    expected = {
        target_file: (
            str(sample.get("prefix_code") or "")
            + str(sample.get("middle_code") or "")
            + str(sample.get("suffix_code") or "")
        )
    }
    context_code = sample.get("context_code", [])
    if isinstance(context_code, list):
        for item in context_code:
            if isinstance(item, list) and len(item) == 2 and isinstance(item[1], str):
                path = _normalize_repo_path(repo_name, item[0])
                expected[path] = item[1]
    return expected


def _compare_repository_files(
    repository_dir: str,
    sample: Dict[str, Any],
    target_file: str
) -> Tuple[bool, int, int]:
    expected_files = _expected_repository_files(sample, target_file)
    target_matches = False
    context_matches = 0
    context_total = 0
    for relative_path, expected_content in expected_files.items():
        file_path = os.path.join(repository_dir, relative_path)
        if relative_path != target_file:
            context_total += 1
        if not os.path.isfile(file_path):
            continue
        with open(file_path, "r", encoding="utf-8", errors="replace") as f:
            matches = (
                _normalize_source_text(f.read())
                == _normalize_source_text(expected_content)
            )
        if relative_path == target_file:
            target_matches = matches
        elif matches:
            context_matches += 1
    return target_matches, context_matches, context_total


def _github_json(url: str, deadline: float, wait_on_rate_limit: bool = True) -> Dict[str, Any]:
    global _GITHUB_API_COOLDOWN_UNTIL, _GITHUB_LAST_SEARCH_AT
    max_attempts = 4 if wait_on_rate_limit else 1
    is_search = "/search/repositories" in url

    for attempt in range(1, max_attempts + 1):
        cooldown_remaining = _GITHUB_API_COOLDOWN_UNTIL - time.monotonic()
        if cooldown_remaining > 0:
            if wait_on_rate_limit and cooldown_remaining <= 180.0 and attempt < max_attempts:
                wait_sec = cooldown_remaining + 1.0
                print(f"⏳ [GitHub Cooldown] Đợi {int(wait_sec)} giây trước khi gọi lại API...")
                time.sleep(wait_sec)
            else:
                raise GitHubRateLimitError(
                    "GitHub API đang trong thời gian nghỉ sau HTTP 429; "
                    f"còn khoảng {int(cooldown_remaining) + 1} giây."
                )

        if is_search:
            min_interval = 2.2 if _github_token() else 6.5
            since_last = time.monotonic() - _GITHUB_LAST_SEARCH_AT
            if since_last < min_interval:
                time.sleep(min_interval - since_last)
            _GITHUB_LAST_SEARCH_AT = time.monotonic()

        request = Request(url, headers=_github_headers(accept_json=True))
        try:
            with urlopen(request, timeout=_request_timeout(deadline, 20.0)) as response:
                return json.loads(response.read().decode("utf-8"))
        except HTTPError as e:
            details = e.read().decode("utf-8", errors="replace")
            lower_details = details.lower()
            if e.code == 429 or (
                e.code == 403
                and ("rate limit" in lower_details or "abuse" in lower_details)
            ):
                retry_delay = 65.0
                headers = e.headers or {}
                retry_after = headers.get("Retry-After")
                if retry_after:
                    try:
                        retry_delay = max(1.0, float(retry_after))
                    except ValueError:
                        pass
                else:
                    reset_at = headers.get("X-RateLimit-Reset")
                    if reset_at:
                        try:
                            retry_delay = max(1.0, float(reset_at) - time.time())
                        except ValueError:
                            pass
                retry_delay = min(retry_delay + 2.0, 180.0)
                _GITHUB_API_COOLDOWN_UNTIL = max(
                    _GITHUB_API_COOLDOWN_UNTIL,
                    time.monotonic() + retry_delay,
                )
                if wait_on_rate_limit and attempt < max_attempts:
                    print(
                        f"⏳ [GitHub HTTP {e.code}] Chạm giới hạn tìm kiếm (lần {attempt}/{max_attempts}); "
                        f"đợi {int(retry_delay)} giây rồi tự động thử lại..."
                    )
                    time.sleep(retry_delay)
                    deadline = time.monotonic() + REPO_SOURCE_TIMEOUT_SECONDS
                    continue
                raise GitHubRateLimitError(
                    "GitHub API đã giới hạn tìm kiếm; tạm ngưng request mới "
                    f"khoảng {int(retry_delay) + 1} giây."
                ) from e
            raise RepositorySourceError(
                f"GitHub API trả HTTP {e.code} khi tìm repository: {details[:300]}"
            ) from e
        except TimeoutError as e:
            raise RepositorySourceTimeoutError(
                f"Request GitHub API vượt timeout {REPO_SOURCE_TIMEOUT_SECONDS:.0f} giây."
            ) from e
        except URLError as e:
            if time.monotonic() >= deadline:
                raise RepositorySourceTimeoutError(
                    f"Vượt quá timeout {REPO_SOURCE_TIMEOUT_SECONDS:.0f} giây khi tìm repository."
                ) from e
            raise RepositorySourceError(f"Không thể kết nối GitHub API: {e}") from e
        except (UnicodeDecodeError, json.JSONDecodeError) as e:
            raise RepositorySourceError(f"Phản hồi GitHub API không hợp lệ: {e}") from e

    raise GitHubRateLimitError("GitHub API vượt quá số lần thử lại sau HTTP 429.")


def _github_raw_file(
    candidate: Dict[str, Any],
    relative_path: str,
    deadline: float
) -> Optional[str]:
    full_name = candidate.get("full_name", "")
    branch = candidate.get("default_branch", "")
    if not full_name or not branch:
        return None

    raw_url = (
        f"https://raw.githubusercontent.com/{quote(full_name, safe='/')}/"
        f"{quote(branch, safe='/')}/{quote(relative_path.replace(os.sep, '/'), safe='/')}"
    )
    request = Request(raw_url, headers=_github_headers(accept_json=False))
    try:
        with urlopen(request, timeout=_request_timeout(deadline, 20.0)) as response:
            return response.read().decode("utf-8")
    except HTTPError as e:
        if e.code == 404:
            return None
        raise RepositorySourceError(
            f"Không thể đọc file từ {full_name}: HTTP {e.code}"
        ) from e
    except TimeoutError as e:
        raise RepositorySourceTimeoutError(
            f"Request file từ {full_name} vượt timeout "
            f"{REPO_SOURCE_TIMEOUT_SECONDS:.0f} giây."
        ) from e
    except (URLError, UnicodeDecodeError) as e:
        if time.monotonic() >= deadline:
            raise RepositorySourceTimeoutError(
                f"Vượt quá timeout {REPO_SOURCE_TIMEOUT_SECONDS:.0f} giây khi xác minh file repo."
            ) from e
        raise RepositorySourceError(f"Không thể đọc file từ GitHub ({full_name}): {e}") from e


def _resolve_github_repository(
    sample: Dict[str, Any],
    target_file: str,
    deadline: float
) -> Dict[str, Any]:
    repo_name = str(sample.get("repo_name", ""))
    query = urlencode({
        "q": f"{repo_name} in:name",
        "per_page": 100,
        "sort": "stars",
        "order": "desc",
    })
    search_url = f"https://api.github.com/search/repositories?{query}"
    response = _github_json(search_url, deadline)
    candidates = [
        item for item in response.get("items", [])
        if item.get("name", "").casefold() == repo_name.casefold()
        and not item.get("private", False)
    ]
    if not candidates:
        raise RepositoryUnavailableError(
            f"GitHub không tìm thấy repository công khai khớp tên '{repo_name}'."
        )

    candidates.sort(
        key=lambda item: (
            not item.get("fork", False),
            item.get("stargazers_count", 0),
        ),
        reverse=True,
    )
    candidates = candidates[:12]

    expected_files = _expected_repository_files(sample, target_file)
    expected_target = _normalize_source_text(expected_files[target_file])
    target_candidates = []
    for candidate in candidates:
        remote_target = _github_raw_file(candidate, target_file, deadline)
        target_matches = (
            remote_target is not None
            and _normalize_source_text(remote_target) == expected_target
        )
        context_matches = 0
        context_total = max(0, len(expected_files) - 1)
        if target_matches:
            for relative_path, expected_content in expected_files.items():
                if relative_path == target_file:
                    continue
                remote_content = _github_raw_file(candidate, relative_path, deadline)
                if (
                    remote_content is not None
                    and _normalize_source_text(remote_content)
                    == _normalize_source_text(expected_content)
                ):
                    context_matches += 1

        target_candidates.append({
            "candidate": candidate,
            "target_matches": target_matches,
            "context_matches": context_matches,
            "context_total": context_total,
        })
        if target_matches and context_matches == context_total:
            break

    if not target_candidates:
        raise RepositoryUnavailableError(
            f"Không tìm được repository '{repo_name}' để xác minh task."
        )

    target_candidates.sort(
        key=lambda item: (
            item["target_matches"],
            item["context_matches"],
            not item["candidate"].get("fork", False),
            item["candidate"].get("stargazers_count", 0),
        ),
        reverse=True,
    )
    best = target_candidates[0]
    best_rank = (
        best["target_matches"],
        best["context_matches"],
        not best["candidate"].get("fork", False),
        best["candidate"].get("stargazers_count", 0),
    )
    tied = [
        item for item in target_candidates
        if (
            item["target_matches"],
            item["context_matches"],
            not item["candidate"].get("fork", False),
            item["candidate"].get("stargazers_count", 0),
        ) == best_rank
    ]
    if len(tied) > 1:
        matches = ", ".join(item["candidate"].get("full_name", "") for item in tied)
        raise RepositoryUnavailableError(
            f"Không phân biệt được repository '{repo_name}' từ tên và file task; ứng viên: {matches}"
        )

    candidate = best["candidate"]
    return {
        "repo_name": repo_name,
        "full_name": candidate["full_name"],
        "clone_url": candidate.get("clone_url") or f"https://github.com/{candidate['full_name']}.git",
        "html_url": candidate.get("html_url"),
        "default_branch": candidate["default_branch"],
        "target_source_matches": best["target_matches"],
        "context_files_matched": best["context_matches"],
        "context_files_checked": best["context_total"],
    }


def _repository_cache_paths(cache_root: str, repo_name: str) -> Tuple[str, str]:
    safe_name = re.sub(r"[^A-Za-z0-9._-]+", "_", repo_name).strip("._-") or "repo"
    digest = hashlib.sha256(repo_name.casefold().encode("utf-8")).hexdigest()[:10]
    cache_key = f"{safe_name[:48]}-{digest}"
    return (
        os.path.join(cache_root, cache_key),
        os.path.join(cache_root, cache_key + ".json"),
    )


def _get_or_clone_repository(
    sample: Dict[str, Any],
    target_file: str,
    args
) -> Tuple[str, Dict[str, Any]]:
    cache_root = getattr(args, "repo_cache_dir", None) or os.path.join(
        args.output_dir, ".repo_cache"
    )
    try:
        os.makedirs(cache_root, exist_ok=True)
    except OSError as e:
        raise RepositorySourceError(
            f"Không tạo được thư mục cache repository '{cache_root}': {e}"
        ) from e
    repo_name = str(sample.get("repo_name", "repo"))
    repository_dir, metadata_path = _repository_cache_paths(cache_root, repo_name)

    if os.path.exists(repository_dir) or os.path.exists(metadata_path):
        if not os.path.isdir(repository_dir) or not os.path.isfile(metadata_path):
            raise RepositorySourceError(
                f"Cache repository chưa hoàn chỉnh cho '{repo_name}': {repository_dir}"
            )
        try:
            with open(metadata_path, "r", encoding="utf-8") as f:
                metadata = json.load(f)
        except (OSError, json.JSONDecodeError) as e:
            raise RepositorySourceError(f"Không đọc được metadata cache '{metadata_path}': {e}") from e
        if metadata.get("repo_name") != repo_name or not os.path.isdir(
            os.path.join(repository_dir, ".git")
        ):
            raise RepositorySourceError(
                f"Cache repository không hợp lệ cho '{repo_name}': {repository_dir}"
            )
        return repository_dir, metadata

    deadline = time.monotonic() + REPO_SOURCE_TIMEOUT_SECONDS
    metadata = _resolve_github_repository(sample, target_file, deadline)
    temp_parent = tempfile.mkdtemp(prefix="exec-repo-", dir=cache_root)
    temp_repository_dir = os.path.join(temp_parent, "repository")
    try:
        result = subprocess.run(
            [
                "git", "clone", "--depth", "1", "--single-branch",
                "--branch", metadata["default_branch"],
                metadata["clone_url"], temp_repository_dir,
            ],
            capture_output=True,
            text=True,
            timeout=_request_timeout(deadline, 300.0),
        )
        if result.returncode != 0:
            raise RepositorySourceError(
                f"Không clone được {metadata['clone_url']}: "
                f"{(result.stderr or result.stdout).strip()}"
            )

        commit_result = subprocess.run(
            ["git", "-C", temp_repository_dir, "rev-parse", "HEAD"],
            capture_output=True,
            text=True,
            timeout=_request_timeout(deadline, 15.0),
        )
        if commit_result.returncode != 0:
            raise RepositorySourceError(
                f"Không xác định được commit của {metadata['full_name']}: "
                f"{commit_result.stderr.strip()}"
            )
        metadata["commit"] = commit_result.stdout.strip()

        expected_files = _expected_repository_files(sample, target_file)
        target_path = os.path.join(temp_repository_dir, target_file)
        metadata["target_source_matches"] = False
        if os.path.isfile(target_path):
            with open(target_path, "r", encoding="utf-8", errors="replace") as f:
                metadata["target_source_matches"] = (
                    _normalize_source_text(f.read())
                    == _normalize_source_text(expected_files[target_file])
                )
        _, metadata["context_files_matched"], metadata["context_files_checked"] = (
            _compare_repository_files(temp_repository_dir, sample, target_file)
        )

        temp_metadata_path = os.path.join(temp_parent, "metadata.json")
        with open(temp_metadata_path, "w", encoding="utf-8") as f:
            json.dump(metadata, f, ensure_ascii=False, indent=2)
        os.replace(temp_repository_dir, repository_dir)
        try:
            os.replace(temp_metadata_path, metadata_path)
        except OSError:
            _rmtree_force(repository_dir)
            raise
    except (subprocess.TimeoutExpired, RepositorySourceTimeoutError) as e:
        raise RepositorySourceTimeoutError(
            f"Quá timeout {REPO_SOURCE_TIMEOUT_SECONDS:.0f} giây khi lấy "
            f"repository '{metadata['full_name']}'."
        ) from e
    except OSError as e:
        raise RepositorySourceError(f"Không thể lưu repository '{repo_name}' vào cache: {e}") from e
    finally:
        try:
            _rmtree_force(temp_parent)
        except FileNotFoundError:
            pass
        except OSError as e:
            print(f"⚠️ Không thể dọn thư mục tạm '{temp_parent}': {e}")

    return repository_dir, metadata


def _task_plan_signature(
    samples: List[Dict[str, Any]],
    args,
    dataset_sha256: str,
) -> Dict[str, Any]:
    cache_root = getattr(args, "repo_cache_dir", None) or os.path.join(
        args.output_dir, ".repo_cache"
    )
    return {
        "version": TASK_PLAN_VERSION,
        "dataset_sha256": dataset_sha256,
        "repo_cache_dir": os.path.normcase(os.path.abspath(cache_root)),
        "samples": [
            {
                "sample_index": sample["_original_index"],
                "repo_name": sample.get("repo_name", "unknown_repo"),
                "file_name": sample.get("file_name", "target.py"),
            }
            for sample in samples
        ],
    }


def _build_task_plan(
    samples: List[Dict[str, Any]],
    args,
    signature: Dict[str, Any],
    existing_plan: Optional[Dict[str, Any]] = None,
    plan_path: Optional[str] = None,
) -> Dict[str, Any]:
    tasks = []
    unavailable_repositories: Dict[str, str] = {}
    existing_by_idx: Dict[int, Dict[str, Any]] = {}
    if existing_plan:
        for t in existing_plan.get("tasks", []):
            existing_by_idx[int(t["sample_index"])] = t

    total_samples = len(samples)
    newly_resolved = 0

    for pos, sample in enumerate(samples, start=1):
        sample_index = sample["_original_index"]
        repo_name = str(sample.get("repo_name", "unknown_repo"))
        repo_key = repo_name.casefold()
        source_metadata: Dict[str, Any] = {}

        prev_task = existing_by_idx.get(sample_index)
        if prev_task is not None:
            prev_reason = str(prev_task.get("skip_reason", ""))
            is_transient = (
                prev_task.get("status") == "skip"
                and (
                    not prev_task.get("repo_unavailable", True)
                    or "429" in prev_reason
                    or "giới hạn" in prev_reason.lower()
                    or "timeout" in prev_reason.lower()
                )
            )
            if not is_transient:
                tasks.append(prev_task)
                continue

        if repo_key in unavailable_repositories:
            reason = unavailable_repositories[repo_key]
            tasks.append({
                "sample_index": sample_index,
                "repo_name": repo_name,
                "file_name": sample.get("file_name", "target.py"),
                "status": "skip",
                "repo_unavailable": True,
                "skip_reason": reason,
                "repo_source_error": reason,
            })
            continue

        try:
            target_file = _normalize_repo_path(
                repo_name, sample.get("file_name", "target.py")
            )
            repository_dir, source_metadata = _get_or_clone_repository(
                sample, target_file, args
            )
            target_matches, _, _ = _compare_repository_files(
                repository_dir, sample, target_file
            )
            if not target_matches:
                raise RepositoryTaskMismatchError(
                    "File target trong repository cache không khớp snapshot task."
                )
            tasks.append({
                "sample_index": sample_index,
                "repo_name": repo_name,
                "file_name": sample.get("file_name", "target.py"),
                "status": "run",
                "repo_unavailable": False,
                "repository_dir": os.path.abspath(repository_dir),
                "repo_metadata": source_metadata,
            })
            newly_resolved += 1
        except RepositorySourceError as e:
            reason = str(e)
            repo_unavailable = not isinstance(
                e, (GitHubRateLimitError, RepositoryTaskMismatchError)
            )
            if repo_unavailable:
                unavailable_repositories[repo_key] = reason
            tasks.append({
                "sample_index": sample_index,
                "repo_name": repo_name,
                "file_name": sample.get("file_name", "target.py"),
                "status": "skip",
                "repo_unavailable": repo_unavailable,
                "skip_reason": reason,
                "repo_source_error": reason,
                "repo_source_url": source_metadata.get("html_url"),
                "repo_source_commit": source_metadata.get("commit"),
            })

        if plan_path and newly_resolved > 0 and newly_resolved % 10 == 0:
            _write_task_plan(plan_path, {"signature": signature, "tasks": tasks})

    return {"signature": signature, "tasks": tasks}


def _validate_task_plan_cache(plan: Dict[str, Any], args) -> None:
    cache_root = getattr(args, "repo_cache_dir", None) or os.path.join(
        args.output_dir, ".repo_cache"
    )
    checked_repositories = set()

    for task in plan["tasks"]:
        if task.get("status") != "run":
            continue

        repo_name = str(task["repo_name"])
        repo_key = repo_name.casefold()
        if repo_key in checked_repositories:
            continue
        checked_repositories.add(repo_key)

        repository_dir, metadata_path = _repository_cache_paths(
            cache_root, repo_name
        )
        planned_repository_dir = os.path.normcase(
            os.path.abspath(task["repository_dir"])
        )
        expected_repository_dir = os.path.normcase(
            os.path.abspath(repository_dir)
        )
        if planned_repository_dir != expected_repository_dir:
            raise TaskPlanInvalidatedError(
                f"Task plan trỏ tới cache khác cho repository '{repo_name}'."
            )
        if not os.path.isdir(os.path.join(repository_dir, ".git")):
            raise TaskPlanInvalidatedError(
                f"Cache repository '{repo_name}' trong task plan không còn hợp lệ. "
                "Không chạy tiếp để tránh hai chế độ dùng tập task khác nhau."
            )

        try:
            with open(metadata_path, "r", encoding="utf-8") as f:
                cached_metadata = json.load(f)
        except (OSError, json.JSONDecodeError) as e:
            raise TaskPlanInvalidatedError(
                f"Không xác minh được cache của '{repo_name}' theo task plan: {e}"
            ) from e

        planned_metadata = task.get("repo_metadata") or {}
        if (
            cached_metadata.get("repo_name") != repo_name
            or cached_metadata.get("commit") != planned_metadata.get("commit")
        ):
            raise TaskPlanInvalidatedError(
                f"Commit cache của '{repo_name}' khác task plan. "
                "Không chạy tiếp để tránh hai chế độ dùng mã nguồn khác nhau."
            )


def _write_task_plan(plan_path: str, plan: Dict[str, Any]) -> None:
    plan_directory = os.path.dirname(os.path.abspath(plan_path))
    os.makedirs(plan_directory, exist_ok=True)
    file_descriptor, temporary_path = tempfile.mkstemp(
        prefix=".exec-task-plan-", suffix=".tmp", dir=plan_directory
    )
    try:
        with os.fdopen(file_descriptor, "w", encoding="utf-8") as f:
            json.dump(plan, f, ensure_ascii=False, indent=2)
            f.write("\n")
        for attempt in range(5):
            try:
                os.replace(temporary_path, plan_path)
                return
            except PermissionError:
                if attempt < 4:
                    time.sleep(0.25)
                else:
                    # Fallback on Windows when an indexer/editor blocks os.replace
                    with open(plan_path, "w", encoding="utf-8") as f:
                        json.dump(plan, f, ensure_ascii=False, indent=2)
                        f.write("\n")
                    return
    except OSError as e:
        raise RuntimeError(
            f"Không thể lưu task plan '{plan_path}': {e}"
        ) from e
    finally:
        if os.path.exists(temporary_path):
            os.remove(temporary_path)


def _load_or_create_task_plan(
    samples: List[Dict[str, Any]],
    args,
    dataset_sha256: str,
) -> Dict[str, Any]:
    plan_path = args.task_plan or os.path.join(
        args.output_dir, "exec_repo_bench_task_plan.json"
    )
    signature = _task_plan_signature(samples, args, dataset_sha256)

    if os.path.isfile(plan_path) and not args.refresh_task_plan:
        try:
            with open(plan_path, "r", encoding="utf-8") as f:
                plan = json.load(f)
        except (OSError, json.JSONDecodeError) as e:
            raise RuntimeError(
                f"Không đọc được task plan '{plan_path}': {e}"
            ) from e
        if plan.get("signature") != signature:
            raise RuntimeError(
                f"Task plan '{plan_path}' không khớp dataset hoặc danh sách task "
                "đang chọn. Dùng --refresh-task-plan khi bắt đầu một bộ so sánh mới, "
                "hoặc chỉ định --task-plan khác."
            )
        if getattr(args, "retry_rate_limited", False):
            print(f"🔄 Đang thử tải lại các task bị 429/timeout trong task plan: {plan_path}")
            plan = _build_task_plan(
                samples, args, signature, existing_plan=plan, plan_path=plan_path
            )
            _validate_task_plan_cache(plan, args)
            _write_task_plan(plan_path, plan)
            print(f"🧭 Đã cập nhật task plan dùng chung: {plan_path}")
            return plan
        _validate_task_plan_cache(plan, args)
        print(f"🧭 Dùng task plan chung: {plan_path}")
        return plan

    print("🧭 Đang xác định trước tập task dùng chung cho mọi chế độ...")
    plan = _build_task_plan(samples, args, signature, plan_path=plan_path)
    _validate_task_plan_cache(plan, args)
    _write_task_plan(plan_path, plan)
    print(f"🧭 Đã lưu task plan dùng chung: {plan_path}")
    return plan


def prepare_sample_workspace(
    sample: Dict[str, Any],
    workspace_dir: str,
    repository_dir: Optional[str] = None
) -> str:
    """
    Tạo workspace từ repository gốc (nếu có), sau đó phủ context và target từ dataset.
    """
    os.makedirs(workspace_dir, exist_ok=True)
    repo_name = sample.get("repo_name", "repo")
    raw_target_file = sample.get("file_name", "target.py")
    target_file = _normalize_repo_path(repo_name, raw_target_file)

    if repository_dir:
        repository_root = os.path.normcase(os.path.realpath(repository_dir))

        def ignore_unsafe_entries(directory, names):
            ignored = []
            for name in names:
                source_path = os.path.join(directory, name)
                if name == ".git":
                    ignored.append(name)
                elif os.path.islink(source_path):
                    link_target = os.path.normcase(os.path.realpath(source_path))
                    try:
                        contained = os.path.commonpath(
                            [repository_root, link_target]
                        ) == repository_root
                    except ValueError:
                        contained = False
                    if not contained:
                        ignored.append(name)
            return ignored

        shutil.copytree(
            repository_dir,
            workspace_dir,
            dirs_exist_ok=True,
            symlinks=True,
            ignore=ignore_unsafe_entries,
        )

    # 1. Ghi toàn bộ các tệp liên quan trong repository từ context_code
    context_code = sample.get("context_code", [])
    if isinstance(context_code, list):
        for item in context_code:
            if isinstance(item, list) and len(item) == 2:
                file_rel_path, content = item
                clean_path = _normalize_repo_path(repo_name, file_rel_path)
                full_path = os.path.join(workspace_dir, clean_path)
                os.makedirs(os.path.dirname(full_path), exist_ok=True)
                with open(full_path, "w", encoding="utf-8", errors="ignore") as f:
                    f.write(content)

    # 2. Ghi tệp mục tiêu (file_name) với prefix + marker + suffix
    prefix_code = sample.get("prefix_code", "")
    suffix_code = sample.get("suffix_code", "")
    target_full_path = os.path.join(workspace_dir, target_file)
    os.makedirs(os.path.dirname(target_full_path), exist_ok=True)

    initial_content = f"{prefix_code}\n# <COMPLETION_POINT_TODO>\n{suffix_code}"
    with open(target_full_path, "w", encoding="utf-8", errors="ignore") as f:
        f.write(initial_content)

    return target_file


def run_repo_native_tests(workspace_dir: str) -> bool:
    """
    Chạy trực tiếp các tệp kiểm thử có sẵn của repository (bằng pytest) trong thư mục mã đã sinh
    để xác nhận tính đúng đắn Pass@1 trên Compiler thật.
    """
    test_files = []
    for root, _, files in os.walk(workspace_dir):
        for f in files:
            if f != "test_harness.py" and (f.startswith("test_") or f.endswith("_test.py")) and f.endswith(".py"):
                test_files.append(os.path.relpath(os.path.join(root, f), workspace_dir))

    if not test_files:
        print(f"⚠️ Không tìm thấy test gốc trong thư mục mã đã sinh: {workspace_dir}")
        return False

    cmd = [sys.executable, "-m", "pytest"] + test_files
    try:
        res = subprocess.run(
            cmd,
            cwd=workspace_dir,
            capture_output=True,
            text=True,
            timeout=30
        )
    except (OSError, subprocess.SubprocessError) as e:
        print(f"❌ Không thể chạy test gốc trong '{workspace_dir}': {e}")
        return False

    if res.returncode != 0:
        print(f"❌ Test gốc thất bại trong '{workspace_dir}':\n{res.stdout}\n{res.stderr}")
    return res.returncode == 0


def _rmtree_force(path: str) -> None:
    """Xóa thư mục kể cả các file chỉ-đọc (như .git/objects/pack trên Windows)."""
    if not path or not os.path.exists(path):
        return

    def _handle_readonly(func, target_path, _exc_info):
        try:
            os.chmod(target_path, stat.S_IWRITE | stat.S_IREAD)
        except OSError:
            pass
        func(target_path)

    try:
        shutil.rmtree(path, onexc=_handle_readonly)
    except TypeError:
        shutil.rmtree(path, onerror=_handle_readonly)


def _cleanup_workspace(workspace_dir: str) -> None:
    """Xóa workspace của một task, thử lại nếu Windows đang khóa tệp."""
    if not workspace_dir or not os.path.exists(workspace_dir):
        return

    for _ in range(3):
        try:
            _rmtree_force(workspace_dir)
            return
        except PermissionError:
            time.sleep(0.2)
        except OSError as e:
            print(f"⚠️ Không thể xóa workspace '{workspace_dir}': {e}")
            return

    if os.path.exists(workspace_dir):
        print(f"⚠️ Không thể xóa workspace '{workspace_dir}' sau 3 lần thử.")


def _build_exec_repo_task_prompt(
    repo: str,
    target_file: str,
    fill_type: str,
    prefix_code: str,
    suffix_code: str,
) -> str:
    return (
        "Đây là tác vụ code completion của benchmark ExecRepoBench, không phải "
        "yêu cầu xây dựng hoặc tái cấu trúc toàn bộ repository.\n"
        f"Repository: '{repo}'.\n"
        "Ngôn ngữ bắt buộc: Python.\n"
        f"Tệp đích duy nhất: '{target_file}'.\n"
        f"Loại vùng cần hoàn thiện: {fill_type}.\n\n"
        "Hãy hoàn thiện chính xác vùng khuyết nằm giữa prefix và suffix dưới đây "
        "trong tệp đích. Loại hoàn thiện cho biết granularity cần giữ; không mở "
        "rộng phần cần sinh thành một hàm, khối hoặc tính năng lớn hơn.\n"
        "Giữ nguyên prefix, suffix và toàn bộ nội dung hiện có bên ngoài vùng khuyết. "
        "Chỉ thay đổi phần cần điền trong tệp đích; không sửa, tạo hoặc xóa các tệp "
        "nguồn khác. Test harness nội bộ do workflow yêu cầu (nếu có) không phải "
        "một phần của nội dung hoàn thiện benchmark.\n"
        "Dùng các tệp repository/context trong workspace để hiểu API và quy ước hiện "
        "có, nhưng không suy đoán yêu cầu nằm ngoài vùng khuyết. Tuân thủ định dạng "
        "đầu ra riêng của agent đang xử lý.\n\n"
        f"Prefix của tệp đích:\n```python\n{prefix_code}\n```\n\n"
        f"Suffix của tệp đích:\n```python\n{suffix_code}\n```"
    )


async def run_single_sample(
    sample_idx: int,
    sample: Dict[str, Any],
    args,
    mode_config: Dict[str, Any],
    planned_repository: Optional[Dict[str, Any]] = None,
) -> Dict[str, Any]:
    repo = sample.get("repo_name", "unknown_repo")
    fill_type = sample.get("fill_type", "Unknown Completion")
    middle_code = sample.get("middle_code", "").strip()

    sample_output_dir = os.path.join(args.output_dir, f"sample_{sample_idx}_{repo}")
    workspace_dir = sample_output_dir
    clean_target_path = sample.get("file_name", "target.py").lstrip("/\\")
    total_cycles = 0
    start_t = time.time()
    repo_source_metadata: Dict[str, Any] = {}
    repo_source_error: Optional[str] = None
    repo_source_verified: Optional[bool] = None
    repo_context_files_matched: Optional[int] = None
    repo_context_files_checked: Optional[int] = None
    try:
        _cleanup_workspace(workspace_dir)
        clean_target_path = _normalize_repo_path(repo, sample.get("file_name", "target.py"))
        try:
            if planned_repository is None:
                repository_dir, repo_source_metadata = _get_or_clone_repository(
                    sample,
                    clean_target_path,
                    args,
                )
            else:
                repository_dir = planned_repository["repository_dir"]
                repo_source_metadata = planned_repository["repo_metadata"]
                if not os.path.isdir(os.path.join(repository_dir, ".git")):
                    raise RepositorySourceError(
                        f"Cache repository '{repo}' không còn tồn tại sau khi tạo task plan."
                    )
            target_matches, context_matches, context_total = _compare_repository_files(
                repository_dir,
                sample,
                clean_target_path,
            )
            repo_source_verified = target_matches
            repo_context_files_matched = context_matches
            repo_context_files_checked = context_total
            if not repo_source_verified:
                raise RepositoryTaskMismatchError(
                    "File target trong repository cache không khớp snapshot task."
                )
            if context_matches != context_total:
                print(
                    "⚠️ File target khớp chính xác; một số file context khác snapshot "
                    f"({context_matches}/{context_total}). Tiếp tục dùng repo này."
                )
        except RepositorySourceError as e:
            if planned_repository is not None:
                raise TaskPlanInvalidatedError(
                    f"Task #{sample_idx} thuộc task plan nhưng repository '{repo}' "
                    f"không còn truy xuất được: {e}"
                ) from e
            repo_source_error = str(e)
            print(
                f"⏭ Bỏ qua mẫu #{sample_idx}: không lấy được repository gốc. Chi tiết: {e}"
            )
            return {
                "sample_index": sample_idx,
                "repo_name": repo,
                "file_name": clean_target_path,
                "fill_type": fill_type,
                "mode": args.mode,
                "skipped": True,
                "repo_unavailable": not isinstance(
                    e, (GitHubRateLimitError, RepositoryTaskMismatchError)
                ),
                "skip_reason": repo_source_error,
                "repo_source_url": repo_source_metadata.get("html_url"),
                "repo_source_commit": repo_source_metadata.get("commit"),
                "repo_source_verified": repo_source_verified,
                "repo_context_files_matched": repo_context_files_matched,
                "repo_context_files_checked": repo_context_files_checked,
                "repo_source_error": repo_source_error,
                "execution_time_seconds": round(time.time() - start_t, 2),
            }

        clean_target_path = prepare_sample_workspace(
            sample,
            workspace_dir,
            repository_dir=repository_dir,
        )

        prefix_code = sample.get("prefix_code", "").strip()
        suffix_code = sample.get("suffix_code", "").strip()

        task_prompt = _build_exec_repo_task_prompt(
            repo=repo,
            target_file=clean_target_path,
            fill_type=fill_type,
            prefix_code=prefix_code,
            suffix_code=suffix_code,
        )

        print("\n" + "═" * 70)
        print(f"🎯 [ExecRepoBench] Mẫu #{sample_idx} | Repo: {repo} | File: {clean_target_path}")
        print(f"📌 Loại hoàn thiện: {fill_type}")
        print(f"🔑 Groundtruth (middle_code): {middle_code}")
        print("═" * 70)

        coordinator = MultiAgentCoordinator(
            output_dir=workspace_dir,
            max_cycles=args.cycles,
            use_docker=args.docker,
            enable_shared_memory=args.share_mem,
            enabled_agents=mode_config["enabled_agents"],
            enable_reviewer_tools=mode_config["reviewer_tools"],
            enable_reviewer_skills=mode_config["reviewer_skills"],
        )

        coord_res = await coordinator.run(
            task_prompt=task_prompt,
            input_folder=workspace_dir,
            target_language="python"
        )
        total_cycles = coord_res.get("total_cycles", 0)
        elapsed = time.time() - start_t
        success = coord_res.get("success", False)
        generated_files = coord_res.get("files", {})

        gen_content = generated_files.get(clean_target_path, "")
        if not gen_content:
            norm_target = clean_target_path.replace("\\", "/").lstrip("./")
            for k, v in generated_files.items():
                norm_k = str(k).replace("\\", "/").lstrip("./")
                if norm_k == norm_target or os.path.basename(norm_k) == os.path.basename(norm_target):
                    gen_content = v
                    break

        extra_files = [
            k for k in generated_files.keys()
            if str(k).replace("\\", "/").lstrip("./") != clean_target_path.replace("\\", "/").lstrip("./")
        ]
        if extra_files:
            print(f"⚠️ Bỏ qua {len(extra_files)} tệp ngoài target '{clean_target_path}': {extra_files[:5]}")

        gen_middle = extract_middle_code(gen_content, prefix_code, suffix_code)

        # Khôi phục workspace sạch và chỉ ghi duy nhất tệp đích trước khi chạy native tests
        _cleanup_workspace(workspace_dir)
        prepare_sample_workspace(
            sample,
            workspace_dir,
            repository_dir=repository_dir,
        )
        if gen_content:
            target_full_p = os.path.join(workspace_dir, clean_target_path)
            os.makedirs(os.path.dirname(target_full_p) or workspace_dir, exist_ok=True)
            with open(target_full_p, "w", encoding="utf-8") as f:
                f.write(gen_content)

        # Chạy kiểm tra bộ test có sẵn của repo trên compiler thật
        native_tests_passed = run_repo_native_tests(workspace_dir)
        pass_at_1 = 1.0 if native_tests_passed else 0.0
        es_score = compute_edit_similarity(gen_middle, middle_code)

        print(f"\n📊 [ĐÁNH GIÁ MẪU #{sample_idx}]")
        print(f"   * Pass@1 (Kiểm thử Compiler thật): {'✅ ĐẠT (1.0)' if pass_at_1 == 1.0 else '❌ CHƯA ĐẠT (0.0)'}")
        print(f"   * Edit Similarity (ES)            : {es_score:.2f}%")
        print(f"   * Native Repo Tests Passed        : {'Có' if native_tests_passed else 'Không'}")

        result_data = {
            "sample_index": sample_idx,
            "repo_name": repo,
            "file_name": clean_target_path,
            "repo_source_url": repo_source_metadata.get("html_url"),
            "repo_source_commit": repo_source_metadata.get("commit"),
            "repo_source_verified": repo_source_verified,
            "repo_context_files_matched": repo_context_files_matched,
            "repo_context_files_checked": repo_context_files_checked,
            "repo_source_error": repo_source_error,
            "fill_type": fill_type,
            "mode": args.mode,
            "middle_code_groundtruth": middle_code,
            "generated_middle_code": gen_middle,
            "pass_at_1": pass_at_1,
            "edit_similarity": es_score,
            "success": success,
            "native_tests_passed": native_tests_passed,
            "total_cycles": total_cycles,
            "execution_time_seconds": round(elapsed, 2),
            "output_directory": workspace_dir
        }
        return result_data

    except Exception as e:
        print(f"❌ Lỗi khi thực thi mẫu #{sample_idx} ({repo}): {e}")
        return {
            "sample_index": sample_idx,
            "repo_name": repo,
            "file_name": clean_target_path,
            "fill_type": fill_type,
            "mode": args.mode,
            "middle_code_groundtruth": middle_code,
            "generated_middle_code": "",
            "pass_at_1": 0.0,
            "edit_similarity": 0.0,
            "error": str(e),
            "success": False,
            "total_cycles": total_cycles,
            "repo_source_url": repo_source_metadata.get("html_url"),
            "repo_source_commit": repo_source_metadata.get("commit"),
            "repo_source_verified": repo_source_verified,
            "repo_context_files_matched": repo_context_files_matched,
            "repo_context_files_checked": repo_context_files_checked,
            "repo_source_error": repo_source_error,
            "execution_time_seconds": round(time.time() - start_t, 2)
        }
    finally:
        if not getattr(args, "keep_workspace", False):
            _cleanup_workspace(workspace_dir)


async def main_async(args):
    mode_config = SYSTEM_MODES[args.mode]
    os.makedirs(args.output_dir, exist_ok=True)

    results_file = args.save_results or os.path.join(args.output_dir, "results_exec.jsonl")

    if not os.path.exists(args.dataset_path):
        print(f"❌ Không tìm thấy tệp dataset ExecRepoBench tại: {args.dataset_path}")
        sys.exit(1)

    with open(args.dataset_path, "rb") as f:
        dataset_bytes = f.read()
    dataset_sha256 = hashlib.sha256(dataset_bytes).hexdigest()

    print("\n" + "=" * 70)
    print("🚀 KHỞI CHẠY BENCHMARK: ExecRepoBench (Compiler Thật sự)")
    print(f"📋 Chế độ (Mode): {args.mode}")
    print(f"📊 Chỉ số đo lường: Pass@1 & Edit Similarity (ES)")
    print(f"🔄 Vòng lặp tối đa: {args.cycles} | Shared Memory: {args.share_mem} | Docker: {args.docker}")
    print(f"📁 Tệp dữ liệu: {args.dataset_path}")
    print(f"📁 Thư mục kết quả: {args.output_dir}")
    print("=" * 70 + "\n")

    samples: List[Dict[str, Any]] = []
    print("📖 Đang tải các bài toán từ test.jsonl...")
    for idx, line in enumerate(io.StringIO(dataset_bytes.decode("utf-8"))):
        if not line.strip():
            continue
        item = json.loads(line)
        item["_original_index"] = idx
        samples.append(item)

    print(f"📊 Tổng số mẫu có sẵn: {len(samples)}")

    if args.sample_idx is not None:
        samples = [s for s in samples if s["_original_index"] == args.sample_idx]
        print(f"🔍 Chỉ định chạy duy nhất mẫu index #{args.sample_idx}: còn {len(samples)} mẫu.")

    if args.repo:
        samples = [s for s in samples if s.get("repo_name", "").lower() == args.repo.lower()]
        print(f"🔍 Đã lọc theo repository '{args.repo}': còn {len(samples)} mẫu.")

    if args.fill_type:
        samples = [s for s in samples if args.fill_type.lower() in s.get("fill_type", "").lower()]
        print(f"🔍 Đã lọc theo fill-type '{args.fill_type}': còn {len(samples)} mẫu.")

    start = max(0, args.start_idx)
    if args.limit and args.limit > 0:
        samples_to_run = samples[start:start + args.limit]
    else:
        samples_to_run = samples[start:]

    print(f"🚀 Bắt đầu thực thi {len(samples_to_run)} mẫu (từ index {start})...\n")
    task_plan = _load_or_create_task_plan(
        samples_to_run, args, dataset_sha256
    )
    run_tasks_cnt = sum(1 for t in task_plan["tasks"] if t.get("status") == "run")
    skip_tasks_cnt = len(task_plan["tasks"]) - run_tasks_cnt
    rate_limit_skips = sum(
        1 for t in task_plan["tasks"]
        if t.get("status") == "skip"
        and ("429" in str(t.get("skip_reason", "")) or "giới hạn" in str(t.get("skip_reason", "")).lower())
    )
    print(
        f"📋 Task plan cố định: {run_tasks_cnt} task hợp lệ (run), "
        f"{skip_tasks_cnt} task bỏ qua (trong đó {rate_limit_skips} task do GitHub 429)."
    )
    if rate_limit_skips > 0:
        print(
            "⚠️ Cảnh báo: Có task bị skip do GitHub 429 trong task plan. "
            "Bạn nên đặt GITHUB_TOKEN trong .env rồi chạy với --retry-rate-limited để tải nốt trước khi benchmark."
        )
    if getattr(args, "prepare_only", False):
        print("✅ Đã hoàn tất chuẩn bị cache & task plan (--prepare-only).")
        return
    task_plan_by_index = {
        task["sample_index"]: task for task in task_plan["tasks"]
    }

    all_results = []
    total_pass = 0.0
    total_es = 0.0
    total_skipped = 0
    total_evaluated = 0

    for sample in samples_to_run:
        original_idx = sample["_original_index"]
        repo_name = str(sample.get("repo_name", "unknown_repo"))
        planned_task = task_plan_by_index[original_idx]
        if planned_task["status"] == "skip":
            reason = planned_task["skip_reason"]
            _cleanup_workspace(
                os.path.join(args.output_dir, f"sample_{original_idx}_{repo_name}")
            )
            print(
                f"⏭ Bỏ qua mẫu #{original_idx} theo task plan: {reason}"
            )
            res = {
                "sample_index": original_idx,
                "repo_name": repo_name,
                "file_name": sample.get("file_name", "target.py"),
                "fill_type": sample.get("fill_type", "Unknown Completion"),
                "mode": args.mode,
                "skipped": True,
                "repo_unavailable": planned_task["repo_unavailable"],
                "skip_reason": reason,
                "repo_source_error": planned_task.get("repo_source_error", reason),
                "repo_source_url": planned_task.get("repo_source_url"),
                "repo_source_commit": planned_task.get("repo_source_commit"),
                "execution_time_seconds": 0.0,
            }
        else:
            res = await run_single_sample(
                original_idx,
                sample,
                args,
                mode_config,
                planned_repository=planned_task,
            )
        all_results.append(res)
        if res.get("skipped"):
            total_skipped += 1
        else:
            total_evaluated += 1
            total_pass += res.get("pass_at_1", 0.0)
            total_es += res.get("edit_similarity", 0.0)

        with open(results_file, "a", encoding="utf-8") as f:
            f.write(json.dumps(res, ensure_ascii=False) + "\n")

    total_run = len(all_results)
    pass_rate = (total_pass / total_evaluated * 100.0) if total_evaluated > 0 else 0.0
    avg_es = (total_es / total_evaluated) if total_evaluated > 0 else 0.0

    fill_type_stats: Dict[str, Dict[str, Any]] = {}
    for result in all_results:
        fill_type = str(result.get("fill_type") or "Unknown Completion")
        stats = fill_type_stats.setdefault(
            fill_type,
            {
                "processed": 0,
                "evaluated": 0,
                "skipped": 0,
                "pass_total": 0.0,
                "es_total": 0.0,
            },
        )
        stats["processed"] += 1
        if result.get("skipped"):
            stats["skipped"] += 1
        else:
            stats["evaluated"] += 1
            stats["pass_total"] += result.get("pass_at_1", 0.0)
            stats["es_total"] += result.get("edit_similarity", 0.0)

    print("\n" + "═" * 70)
    print("🏁 [TỔNG KẾT BENCHMARK EXECREPOBENCH]")
    print(f"- Tổng số task đã xử lý          : {total_run}")
    print(f"- Task được đánh giá             : {total_evaluated}")
    print(f"- Task bị bỏ qua (không lấy được repo): {total_skipped}")
    print(f"- Pass@1 (trên task được đánh giá): {total_pass:.0f}/{total_evaluated} ({pass_rate:.2f}%)")
    print(f"- Edit Similarity (ES) trung bình: {avg_es:.2f}%")
    print("\n📂 [TỔNG HỢP THEO FILL TYPE]")
    for fill_type, stats in sorted(fill_type_stats.items(), key=lambda item: item[0].casefold()):
        evaluated = stats["evaluated"]
        type_pass_rate = (
            stats["pass_total"] / evaluated * 100.0 if evaluated > 0 else 0.0
        )
        type_avg_es = stats["es_total"] / evaluated if evaluated > 0 else 0.0
        print(f"- Fill type: {fill_type}")
        print(
            f"  * Tasks: {stats['processed']} | "
            f"Được đánh giá: {evaluated} | Bỏ qua: {stats['skipped']}"
        )
        print(
            f"  * Pass@1: {stats['pass_total']:.0f}/{evaluated} "
            f"({type_pass_rate:.2f}%)"
        )
        print(f"  * Edit Similarity (ES) trung bình: {type_avg_es:.2f}%")
    print(f"- Tệp kết quả chi tiết            : {results_file}")
    print("═" * 70 + "\n")


def main():
    args = parse_arguments()
    asyncio.run(main_async(args))


if __name__ == "__main__":
    main()
