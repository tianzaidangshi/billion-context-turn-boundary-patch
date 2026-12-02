# -*- coding: utf-8 -*-
"""给 billion-context 打「回合边界」系列补丁（共四处）。

四处改动，互相独立、可单独打：

  1. 回合边界      —— 把 `const shouldInject=injectedTier!==null;` 换成先算
                     `_inTurn` / `_wroteThisTurn` 两个布尔，轮内不再注入压缩提醒。
  2. 轮末豁免      —— 插入 `_turnEndExempt(ctx)`，把拒绝条件改成
                     `if(gate?.requireNudge&&!gate.armed&&!_turnEndExempt(ctx)){`。
  3. 旧块退场      —— 在 `blocksUpsert.run(b2.blockId…);` 之后追加一行
                     `UPDATE blocks SET active=0 WHERE … start_seq>=? AND end_seq<=?`，
                     新块完全覆盖旧块时让旧块退场。
  4. 单轮只压一次  —— 插入 `_compressedThisTurn(ctx)`，把条件改成
                     `if((…&&!_turnEndExempt(ctx))||_compressedThisTurn(ctx)){`。
                     依赖第 2 处，需先打 2 再打 4。

路径默认自动探测：

- 目标文件：`%USERPROFILE%\\.dsh\\profiles\\*\\node_modules\\billion-context\\dist\\index.js`
  只找到一个就用；多个时优先 `desktop`；仍有歧义就列出来等人指定。
- 备份目录：脚本所在目录的上一级下的 `runtime/backup`，没有就新建。

用法：

    python apply.py                 # 按 1→2→3→4 顺序全打（已打过的自动跳过）
    python apply.py --patch 3       # 只打第 3 处，可重复：--patch 1 --patch 4
    python apply.py --dry-run       # 只检查锚点，不写文件
    python apply.py --list          # 看四处各自状态
    python apply.py --target PATH    # 手动指定 dist/index.js
    python apply.py --backup-dir DIR # 手动指定备份目录

每一处都要求锚点在文件里**恰好出现 1 次**，且以幂等标记判断是否已打；
不满足就中止、不动文件——这是故意设计，不要在断言失败时绕过写入。

适用版本：billion-context 0.1.216 ～ 0.1.218 的打包产物。
插件升级/重装会覆盖 index.js，升级后重跑一次即可。
"""
import argparse
import shutil
import sys
import time
from pathlib import Path

# ---------------------------------------------------------------- 第 1 处
P1_MARK = "_turnBoundaryOn"
P1_OLD = "const shouldInject=injectedTier!==null;"
P1_NEW = (
    'const shouldInjectRaw=injectedTier!==null;let _inTurn=false,_wroteThisTurn=false;'
    "{const _msgs=input.messages||[];for(let _i=_msgs.length-1;_i>=0;_i--){const _m=_msgs[_i];if(!_m)continue;"
    'const _ct=_m.contentType;if(_m.role==="assistant"&&(_ct===void 0||_ct==="text"))break;'
    'if(_ct==="tool-call"||_ct==="tool-result")_inTurn=true}'
    "let _lastUser=-1;for(let _i=_msgs.length-1;_i>=0;_i--){if(_msgs[_i]&&_msgs[_i].role===\"user\"){_lastUser=_i;break}}"
    "for(let _i=_lastUser+1;_i<_msgs.length;_i++){const _m=_msgs[_i];"
    'if(_m&&_m.contentType==="tool-call"&&typeof _m.toolName==="string"&&'
    "/^(write|edit|multi_edit|apply_patch|notebook_edit)$/i.test(_m.toolName)){_wroteThisTurn=true;break}}}"
    "const _turnBoundaryOn=(config.nudge&&config.nudge.turnBoundaryOnly)!==false;"
    "const shouldInject=_turnBoundaryOn?shouldInjectRaw&&(emergencyOverride||(!_inTurn&&_wroteThisTurn)):shouldInjectRaw;"
)

# ---------------------------------------------------------------- 第 2 处
P2_MARK = "_turnEndExempt"
P2_ANCHOR_FUNC = "function applyRanges(parsed,ctx,opts){"
P2_OLD = "if(gate?.requireNudge&&!gate.armed){"
P2_NEW = "if(gate?.requireNudge&&!gate.armed&&!_turnEndExempt(ctx)){"
P2_HELPER = (
    "function _turnEndExempt(ctx){try{const msgs=ctx.messages||[];let lu=-1;"
    'for(let i=msgs.length-1;i>=0;i--){if(msgs[i]&&msgs[i].role==="user"){lu=i;break}}'
    "if(lu<0)return false;let wrote=false,compressed=0;"
    "for(let i=lu+1;i<msgs.length;i++){const m=msgs[i];if(!m)continue;"
    'if(m.contentType==="tool-call"&&typeof m.toolName==="string"){'
    "if(/^(write|edit|multi_edit|apply_patch|notebook_edit)$/i.test(m.toolName))wrote=true;"
    "if(/^compress$/i.test(m.toolName))compressed++}}"
    "return wrote&&compressed<1}catch(e){return false}}"
)

# ---------------------------------------------------------------- 第 3 处
P3_MARK = "__deactCovered"
P3_PREFIX = "blocksUpsert.run(b2.blockId"
P3_INJECT = (
    "try{if(bStartSeq>=0&&bEndSeq>=bStartSeq)"
    "(this.__deactCovered||(this.__deactCovered=this.db.prepare("
    '"UPDATE blocks SET active=0 WHERE session_id=? AND active=1 AND block_id<>? '
    'AND start_seq>=? AND end_seq<=?")))'
    ".run(s3.sessionId,b2.blockId,bStartSeq,bEndSeq)}catch{}"
)

# ---------------------------------------------------------------- 第 4 处
P4_MARK = "_compressedThisTurn"
P4_OLD = "if(gate?.requireNudge&&!gate.armed&&!_turnEndExempt(ctx)){"
P4_NEW = "if((gate?.requireNudge&&!gate.armed&&!_turnEndExempt(ctx))||_compressedThisTurn(ctx)){"
P4_HELPER = (
    "function _compressedThisTurn(ctx){try{const msgs=ctx.messages||[];let lu=-1;"
    'for(let i=msgs.length-1;i>=0;i--){if(msgs[i]&&msgs[i].role==="user"){lu=i;break}}'
    "if(lu<0)return false;for(let i=lu+1;i<msgs.length;i++){const m=msgs[i];"
    'if(m&&m.contentType==="tool-call"&&typeof m.toolName==="string"&&/^compress$/i.test(m.toolName))return true}'
    "return false}catch(e){return false}}"
)

PATCHES = {
    1: ("回合边界（轮内不注入提醒）", P1_MARK),
    2: ("轮末豁免（写过文件且未压过就放行）", P2_MARK),
    3: ("旧块退场（已被完全覆盖的旧块置 inactive）", P3_MARK),
    4: ("单轮只压一次", P4_MARK),
}


def find_target():
    """返回 (target, candidates)。target 为 None 表示需要人工指定。"""
    root = Path.home() / ".dsh" / "profiles"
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


def apply_patch(n: int, s: str, verbose: bool = True):
    """返回 (新内容, 是否改动, 错误信息)。错误时新内容为 None。"""
    mark = PATCHES[n][1]
    if mark in s:
        return s, False, None

    if n == 1:
        c = s.count(P1_OLD)
        if c != 1:
            return None, False, "第 1 处锚点出现 %d 次（预期 1 次）：%r" % (c, P1_OLD)
        return s.replace(P1_OLD, P1_NEW), True, None

    if n == 2:
        c1, c2 = s.count(P2_OLD), s.count(P2_ANCHOR_FUNC)
        if c1 != 1:
            return None, False, "第 2 处拒绝条件出现 %d 次（预期 1 次）：%r" % (c1, P2_OLD)
        if c2 != 1:
            return None, False, "applyRanges 出现 %d 次（预期 1 次）" % c2
        return s.replace(P2_OLD, P2_NEW).replace(P2_ANCHOR_FUNC, P2_HELPER + P2_ANCHOR_FUNC), True, None

    if n == 3:
        hits = s.count(P3_PREFIX)
        if hits != 1:
            return None, False, "blocksUpsert 前缀出现 %d 次（预期 1 次）" % hits
        start = s.index(P3_PREFIX)
        end = s.index(";", start) + 1
        return s[:end] + P3_INJECT + s[end:], True, None

    if n == 4:
        if P2_MARK not in s:
            return None, False, "第 4 处依赖第 2 处：请先打 --patch 2"
        c1, c2 = s.count(P4_OLD), s.count(P2_ANCHOR_FUNC)
        if c1 != 1:
            return None, False, "第 4 处锚点出现 %d 次（预期 1 次）：%r" % (c1, P4_OLD)
        if c2 != 1:
            return None, False, "applyRanges 出现 %d 次（预期 1 次）" % c2
        return s.replace(P2_ANCHOR_FUNC, P4_HELPER + P2_ANCHOR_FUNC).replace(P4_OLD, P4_NEW), True, None

    return None, False, "未知补丁编号 %d" % n


def main() -> int:
    ap = argparse.ArgumentParser(description="给 billion-context 打回合边界系列补丁（四处）")
    ap.add_argument("--patch", type=int, action="append", metavar="N",
                    help="只打指定编号（1/2/3/4），可重复；默认按 1→2→3→4 全打")
    ap.add_argument("--target", default=None, help="手动指定 dist/index.js")
    ap.add_argument("--backup-dir", default=None, help="手动指定备份目录")
    ap.add_argument("--dry-run", action="store_true", help="只检查，不写文件")
    ap.add_argument("--list", action="store_true", help="列出四处状态后退出")
    args = ap.parse_args()

    if args.target:
        target = Path(args.target).expanduser()
        if not target.is_file():
            print("[x] 指定的文件不存在：%s" % target)
            return 1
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

    s = target.read_text(encoding="utf-8", errors="strict")
    print("[i] 目标文件：%s" % target)

    if args.list:
        for n in sorted(PATCHES):
            print("    %d. %-40s %s" % (n, PATCHES[n][0], "已打" if PATCHES[n][1] in s else "未打"))
        return 0

    order = args.patch or [1, 2, 3, 4]
    order = [n for n in order if n in PATCHES] if args.patch else order
    if args.patch and len(order) != len(args.patch):
        print("[x] --patch 只接受 1/2/3/4")
        return 1

    todo = [n for n in order if PATCHES[n][1] not in s]
    if not todo:
        print("[=] 四处补丁都在，无需重复。")
        return 0

    if args.dry_run:
        for n in todo:
            new, changed, err = apply_patch(n, s)
            if err:
                print("[x] 第 %d 处检查失败：%s" % (n, err))
                return 1
            s = new
        print("[=] dry-run：锚点检查通过，将打 " + "、".join("第%d处" % n for n in todo) + "（未写入）。")
        return 0

    if args.backup_dir:
        backup_dir = Path(args.backup_dir).expanduser()
    else:
        backup_dir = Path(__file__).resolve().parent.parent / "runtime" / "backup"
    backup_dir.mkdir(parents=True, exist_ok=True)
    stamp = time.strftime("%Y%m%d-%H%M%S")
    backup = backup_dir / ("bc-index.js.%s" % stamp)
    shutil.copy2(target, backup)
    print("[+] 已备份到 %s" % backup)

    for n in todo:
        new, changed, err = apply_patch(n, s)
        if err:
            print("[x] 第 %d 处失败：%s" % (n, err))
            print("    已中止，文件未写入。")
            return 1
        s = new
        if changed:
            print("[+] 已打第 %d 处：%s" % (n, PATCHES[n][0]))

    target.write_text(s, encoding="utf-8", newline="")
    print("[+] 已写入，%d 字节" % len(s.encode("utf-8")))
    print("[!] 需要完全退出 DSH 再打开，补丁才会生效。")
    return 0


if __name__ == "__main__":
    sys.exit(main())
