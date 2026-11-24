# -*- coding: utf-8 -*-
"""给 billion-context 打「回合边界 + 轮末豁免」补丁。

它做两件事（共三处改动）：

1. 替换 `const shouldInject=injectedTier!==null;`，改成先算两个布尔：
   - `_inTurn`：最后一条用户消息之后还有工具调用 -> 这一轮还没结束；
   - `_wroteThisTurn`：这一轮调用过 write/edit/multi_edit/apply_patch/notebook_edit。
   再由 `nudge.turnBoundaryOnly`（默认 true）决定放行：
   `shouldInjectRaw && (emergencyOverride || (!_inTurn && _wroteThisTurn))`。
2. 在 `function applyRanges(parsed,ctx,opts){` 之前插入 `_turnEndExempt(ctx)`：
   本轮写过文件、且本轮还没压过 -> 返回 true；
   并把拒绝条件 `if(gate?.requireNudge&&!gate.armed){`
   改成 `if(gate?.requireNudge&&!gate.armed&&!_turnEndExempt(ctx)){`

路径默认自动探测，不需要改脚本：

- 目标文件：在 ``%USERPROFILE%\\.dsh\\profiles\\*\\node_modules\\billion-context\\dist\\index.js``
  里找。只找到一个就直接用；找到多个时优先 desktop；仍有歧义就把候选列出来，让人手动指定。
- 备份目录：脚本所在目录的上一级下的 ``runtime/backup``（即工作区的 ``runtime/backup``），
  没有就新建。

可选参数：

    --target PATH       手动指定要打补丁的 dist/index.js
    --backup-dir PATH   手动指定备份目录
    --dry-run           只检查、不写文件

可重复运行：文件里已经有 `_turnEndExempt` 就直接退出，返回码 0。

适用版本：billion-context 0.1.216 的打包产物。版本不符时断言会失败并中止，
这是故意的——不要绕过断言强行写入。
"""
import argparse
import re
import shutil
import sys
import time
from pathlib import Path

HELPER = (
    "function _turnEndExempt(ctx){try{const msgs=ctx.messages||[];let lu=-1;"
    'for(let i=msgs.length-1;i>=0;i--){if(msgs[i]&&msgs[i].role==="user"){lu=i;break}}'
    "if(lu<0)return false;let wrote=false,compressed=0;"
    "for(let i=lu+1;i<msgs.length;i++){const m=msgs[i];if(!m)continue;"
    'if(m.contentType==="tool-call"&&typeof m.toolName==="string"){'
    "if(/^(write|edit|multi_edit|apply_patch|notebook_edit)$/i.test(m.toolName))wrote=true;"
    "if(/^compress$/i.test(m.toolName))compressed++}}"
    "return wrote&&compressed<1}catch(e){return false}}"
)
P1_OLD = "const shouldInject=injectedTier!==null;"
P1_NEW = 'const shouldInjectRaw=injectedTier!==null;let _inTurn=false,_wroteThisTurn=false;{const _msgs=input.messages||[];for(let _i=_msgs.length-1;_i>=0;_i--){const _m=_msgs[_i];if(!_m)continue;const _ct=_m.contentType;if(_m.role==="assistant"&&(_ct===void 0||_ct==="text"))break;if(_ct==="tool-call"||_ct==="tool-result")_inTurn=true}let _lastUser=-1;for(let _i=_msgs.length-1;_i>=0;_i--){if(_msgs[_i]&&_msgs[_i].role==="user"){_lastUser=_i;break}}for(let _i=_lastUser+1;_i<_msgs.length;_i++){const _m=_msgs[_i];if(_m&&_m.contentType==="tool-call"&&typeof _m.toolName==="string"&&/^(write|edit|multi_edit|apply_patch|notebook_edit)$/i.test(_m.toolName)){_wroteThisTurn=true;break}}}const _turnBoundaryOn=(config.nudge&&config.nudge.turnBoundaryOnly)!==false;const shouldInject=_turnBoundaryOn?shouldInjectRaw&&(emergencyOverride||(!_inTurn&&_wroteThisTurn)):shouldInjectRaw;'

ANCHOR = "function applyRanges(parsed,ctx,opts){"
OLD = "if(gate?.requireNudge&&!gate.armed){"
NEW = "if(gate?.requireNudge&&!gate.armed&&!_turnEndExempt(ctx)){"


def find_target():
    """返回 (target, candidates)。target 为 None 表示需要人工指定。"""
    home = Path.home()
    root = home / ".dsh" / "profiles"
    if not root.is_dir():
        return None, []
    found = sorted(root.glob("*/node_modules/billion-context/dist/index.js"))
    if not found:
        return None, []
    if len(found) == 1:
        return found[0], found
    desktop = [p for p in found if "desktop" in str(p)]
    if desktop:
        return desktop[0], found
    return None, found


def main() -> int:
    ap = argparse.ArgumentParser(add_help=True, description="给 billion-context 打轮末豁免补丁")
    ap.add_argument("--target", default=None, help="手动指定 dist/index.js")
    ap.add_argument("--backup-dir", default=None, help="手动指定备份目录")
    ap.add_argument("--dry-run", action="store_true", help="只检查，不写文件")
    args = ap.parse_args()

    if args.target:
        target = Path(args.target).expanduser()
        if not target.is_file():
            print(f"[x] 指定的文件不存在：{target}")
            return 1
        found = [target]
    else:
        target, found = find_target()
        if target is None:
            if found:
                print("[x] 找到多个 profile，不知道该改哪个，请用 --target 指定：")
                for p in found:
                    print("    " + str(p))
            else:
                print("[x] 没找到 billion-context 的 dist/index.js")
                print("    确认插件已装，并且 DSH 用的是 .dsh/profiles 这套目录。")
            return 1

    print(f"[i] 目标文件：{target}")
    s = target.read_text(encoding="utf-8", errors="strict")

    need1 = "_turnBoundaryOn" not in s   # 第一处：shouldInject 的两个布尔
    need2 = "_turnEndExempt" not in s    # 第二处：轮末豁免

    if not need1 and not need2:
        print("[=] 两处补丁都在，无需重复。")
        return 0

    if need1 and s.count(P1_OLD) != 1:
        print(f"[x] shouldInject 锚点出现 {s.count(P1_OLD)} 次（预期 1 次），文件可能已被改过，未动手。")
        print("    匹配片段：" + repr(P1_OLD))
        return 1
    if need2 and s.count(OLD) != 1:
        print(f"[x] 拒绝条件出现 {s.count(OLD)} 次（预期 1 次），文件可能已被改过，未动手。")
        print("    匹配片段：" + repr(OLD))
        return 1
    if need2 and s.count(ANCHOR) != 1:
        print(f"[x] applyRanges 出现 {s.count(ANCHOR)} 次（预期 1 次），未动手。")
        print("    匹配片段：" + repr(ANCHOR))
        return 1

    todo = [n for n, f in (("shouldInject 两布尔", need1), ("轮末豁免", need2)) if f]
    if args.dry_run:
        print("[=] dry-run：锚点检查通过，将打 " + "、".join(todo) + "（未写入）。")
        return 0

    if args.backup_dir:
        backup_dir = Path(args.backup_dir).expanduser()
    else:
        backup_dir = Path(__file__).resolve().parent.parent / "runtime" / "backup"
    backup_dir.mkdir(parents=True, exist_ok=True)
    stamp = time.strftime("%Y%m%d-%H%M%S")
    backup = backup_dir / f"bc-index.js.{stamp}"
    shutil.copy2(target, backup)
    print(f"[+] 已备份到 {backup}")

    if need1:
        s = s.replace(P1_OLD, P1_NEW)
        print("[+] 已插入 shouldInject 两布尔（回合边界 + 本轮写过文件）")
    if need2:
        s = s.replace(OLD, NEW).replace(ANCHOR, HELPER + ANCHOR)
        print("[+] 已插入轮末豁免 _turnEndExempt")

    target.write_text(s, encoding="utf-8", newline="")
    print(f"[+] 已写入，{len(s.encode('utf-8'))} 字节")
    print("[!] 需要完全退出 DSH 再打开，补丁才会生效。")
    return 0


if __name__ == "__main__":
    sys.exit(main())
