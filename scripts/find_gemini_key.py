"""예전 프로젝트(.env)에 저장해 둔 Gemini API 키를 찾아 이 프로젝트 .env에 옮긴다.

키 값은 화면에 앞 4자리·뒤 4자리만 보여 준다.
"""
import re
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
HOME = Path.home()
SEARCH = [HOME / "Desktop", HOME / "Documents", HOME / "smartdoc-ai", HOME / "paper-projects"]
PAT = re.compile(r"^\s*(GEMINI_API_KEY|GOOGLE_API_KEY|GENAI_API_KEY)\s*=\s*['\"]?(AIza[0-9A-Za-z_\-]{30,})")


def env_files():
    for base in SEARCH:
        if not base.exists():
            continue
        for p in base.rglob(".env*"):
            parts = {x.lower() for x in p.parts}
            if "rule-agent" in parts or "node_modules" in parts or ".venv" in parts or "venv" in parts:
                continue
            if p.is_file() and p.stat().st_size < 100_000 and len(p.relative_to(base).parts) <= 5:
                yield p


def main():
    found = []
    for p in env_files():
        try:
            for line in p.read_text(encoding="utf-8", errors="ignore").splitlines():
                m = PAT.match(line)
                if m:
                    found.append((p.stat().st_mtime, p, m.group(2)))
        except OSError:
            pass
    if not found:
        print("예전 프로젝트에서 Gemini 키를 찾지 못했습니다.")
        print("https://aistudio.google.com/apikey 에서 새로 발급해 .env에 GEMINI_API_KEY=키 로 넣어 주세요.")
        return
    found.sort(reverse=True)  # 가장 최근에 수정된 파일의 키 사용
    _, src, key = found[0]
    env = ROOT / ".env"
    lines = [l for l in env.read_text(encoding="utf-8").splitlines() if not l.startswith("GEMINI_API_KEY=")] if env.exists() else []
    lines.append(f"GEMINI_API_KEY={key}")
    env.write_text("\n".join(lines) + "\n", encoding="utf-8")
    keys = {k for _, _, k in found}
    print(f"찾은 위치: {src}")
    print(f"키: {key[:4]}...{key[-4:]}  → rule-agent\\.env 에 저장했습니다.")
    if len(keys) > 1:
        print(f"(참고) 서로 다른 키가 {len(keys)}개 있어 가장 최근 파일의 키를 썼습니다.")


if __name__ == "__main__":
    main()
