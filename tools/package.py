#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""claude.ai·Claude Desktop 업로드용 ZIP을 만든다.

사용:  python3 tools/package.py [출력 폴더, 기본 dist]

Claude Code는 저장소의 스킬을 그대로 읽지만, 업로드 쪽은 다르다:
  - ZIP 최상위가 스킬 이름과 같은 폴더여야 한다
  - 프런트매터에 Claude Code 전용 키(argument-hint)가 있으면 거부한다
  - `${CLAUDE_SKILL_DIR}`, `$ARGUMENTS`를 치환하지 않는다
원본은 그대로 두고 ZIP 안의 SKILL.md만 바꾼다.
"""
import pathlib
import re
import sys
import zipfile

ROOT = pathlib.Path(__file__).resolve().parent.parent
SKILLS = ("reverse-spec", "reverse-prd")
ALLOWED_KEYS = {"name", "description", "license", "allowed-tools", "metadata", "compatibility"}
NOTE = ("> `<스킬 폴더>`는 이 `SKILL.md`가 있는 폴더의 절대 경로다. `<사용자 요청>`은 사용자가 말한\n"
        "> 대상 경로와 옵션이다. 명령을 실행하기 전에 실제 값으로 바꾼다.\n")


def upload_skill_md(text: str) -> str:
    m = re.match(r"---\n(.*?)\n---\n", text, re.S)
    if not m:
        raise ValueError("SKILL.md에 프런트매터가 없습니다")
    kept, keep = [], True
    for line in m.group(1).split("\n"):
        key = re.match(r"([A-Za-z][\w-]*):", line)  # 들여쓴 줄은 앞 키의 이어지는 값
        if key:
            keep = key.group(1) in ALLOWED_KEYS
        if keep:
            kept.append(line)
    body = text[m.end():].replace("${CLAUDE_SKILL_DIR}", "<스킬 폴더>").replace("$ARGUMENTS", "<사용자 요청>")
    return "---\n" + "\n".join(kept) + "\n---\n\n" + NOTE + body


def build(out_dir: pathlib.Path) -> list:
    out_dir.mkdir(parents=True, exist_ok=True)
    built = []
    for skill in SKILLS:
        target = out_dir / f"{skill}.zip"
        with zipfile.ZipFile(target, "w", zipfile.ZIP_DEFLATED) as z:
            for f in sorted((ROOT / skill).rglob("*")):
                rel = f.relative_to(ROOT)
                if not f.is_file() or "__pycache__" in rel.parts or any(p.startswith(".") for p in rel.parts):
                    continue
                if f.name == "SKILL.md":
                    z.writestr(rel.as_posix(), upload_skill_md(f.read_text(encoding="utf-8")))
                else:
                    z.write(f, rel.as_posix())
            z.write(ROOT / "LICENSE", f"{skill}/LICENSE")  # MIT: 배포본에 고지 필요
        built.append(target)
    return built


if __name__ == "__main__":
    for path in build(pathlib.Path(sys.argv[1] if len(sys.argv) > 1 else ROOT / "dist")):
        print(f"✅ {path} ({path.stat().st_size // 1024} KB)")
