"""出包序号：`app/sbs/paths.py` 里的 APP_ALPHA。

版本号固定 1.0.0，每次出包在后面追加 `-<通道>-<n>`（alpha / beta 见 APP_CHANNEL）
区分迭代。序号存在 paths.py 里，构建脚本先 +1 再打包，这样源码里的数字永远是
"上一次用过的"，下一次构建自然就是新号。

命令行：（标准输出只有一行数字，方便构建脚本取值）

    python tools/bump_alpha.py --show      # 当前序号
    python tools/bump_alpha.py             # 序号 +1 并写回
    python tools/bump_alpha.py --set 7     # 指定序号并写回（重出同一版）
"""

from __future__ import annotations

import argparse
import re
import sys
from pathlib import Path

PATHS = Path(__file__).resolve().parents[1] / "app" / "sbs" / "paths.py"
_PATTERN = re.compile(r"^APP_ALPHA = (\d+)$", re.MULTILINE)


def current() -> int:
    text = PATHS.read_text(encoding="utf-8")
    match = _PATTERN.search(text)
    if match is None:
        raise SystemExit(f"{PATHS} 里找不到 APP_ALPHA = <数字>")
    return int(match.group(1))


def write(value: int) -> None:
    text = PATHS.read_text(encoding="utf-8")
    PATHS.write_text(_PATTERN.sub(f"APP_ALPHA = {value}", text, count=1), encoding="utf-8")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="读写开发版 alpha 序号")
    parser.add_argument("--show", action="store_true", help="只打印当前序号")
    parser.add_argument("--set", type=int, default=None, metavar="N", help="指定序号")
    args = parser.parse_args(argv)

    value = current()
    if args.set is not None:
        if args.set < 1:
            raise SystemExit("序号必须 >= 1")
        value = args.set
        write(value)
    elif not args.show:
        value += 1
        write(value)
    print(value)
    return 0


if __name__ == "__main__":
    sys.exit(main())
