# -*- coding: utf-8 -*-
"""给 billion-context 打「回合边界」系列补丁（共四处）。

四处改动，互相独立、可单独打：

  1. 回合边界       —— 把 `const shouldInject=injectedTier!==null;` 换成先算
                     `_inTurn` / `_wroteThisTurn` 两个布尔，轮内不再注入压缩提醒。
  2. 轮末豁免       —— 插入 `_turnEndExempt(ctx)`，把拒绝条件改成
                     `if(gate?.requireNudge&&!gate.armed&&!_turnEndExempt(ctx)){`。
  3. 旧块退场       —— 在 `blocksUpsert.run(b2.blockId…;` 之后追加一行
                     `UPDATE blocks SET active=0 WHERE … start_seq>=? AND end_seq<=?`；
                     新块完全覆盖旧块时让旧块退场。
  4. 单轮只压一次  —— 插入 `_compressedThisTurn(ctx)`，把条件改成
                     `if((…&&!_turnEndExempt(ctx))||_compressedThisTurn(ctx)){`。
                     依赖第 2 处，需先打 2 再打 4。

适用版本
  0.1.216 ~ 0.1.218：单文件 `dist/index.js`
  0.1.219+：拆成 `dist/index.js`（入口）+ `dist/chunks/*.js`（真正的代码）
  本脚本两边都认：把 `dist` 下的 js 全读进来，四处锚点各在哪个文件就在哪个文件里打。

用法：
    python apply.py                 # 按 1→2→3→4 顺序全打（已打过的自动跳过）
    python apply.py --patch 3       # 只打第 3 处，可重复：--patch 1 --patch 4
    python apply.py --dry-run       # 只检查锚点，不写文件
    python apply.py --list          # 看四处各自状态
    python apply.py --target PATH   # 手动指定 billion-context 的 dist 目录（或里面的某个 js）
    python apply.py --backup-dir DIR # 手动指定备份目录

每一处都要求锚点在它所在的文件里**恰好出现 1 次**，且以幂等标记判断是否已打；
不满足就中止、不动文件——这是故意设计，不要在断言失败时绕过写入。
插件升级/重装会覆盖这些文件，升级后重跑一次即可。
"""
import argparse
import shutil
import subprocess
import sys
import time
from pathlib import Path

# ---------------------------------------------------------------- 第 1 处
P1_MARK = "_turnBoundaryOn"
P1_OLD = "const shouldInject=injectedTier!==null;"
P1_NEW = (
    'const shouldInjectRaw=injectedTier!==null;let _inTurn=false,_wroteThisTurn=false;'
    '{const _msgs=input.messages||[];for(let _i=_msgs.length-1;_i>=0;_i--){const _m=_msgs[_i];if(!_m)continue;'
    'const _ct=_m.contentType;if(_m.role==="assistant"&&(_ct===void 0||_ct==="text"))break;'
    'if(_ct==="tool-call"||_ct==="tool-result")_inTurn=true}'
    'let _lastUser=-1;for(let _i=_msgs.length-1;_i>=0;_i--){if(_msgs[_i]&&_msgs[_i].role==="user"){_lastUser=_i;break}}'
    'for(let _i=_lastUser+1;_i<_msgs.length;_i++){const _m=_msgs[_i];'
    'if(_m&&_m.contentType==="tool-call"&&typeof _m.toolName==="string"&&'
    '/^(write|edit|multi_edit|apply_patch|notebook_edit)$/i.test(_m.toolName)){_wroteThisTurn=true;break}}}'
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


def find_dist_dirs():
    root = Path.home() / ".dsh" / "profiles"
    if not root.is_dir():
        return []
    return sorted(root.glob("*/node_modules/billion-context/dist"))


def resolve_dist(target):
    """--target 可以是 dist 目录，也可以是里面的一个 .js 文件。"""
    if not target:
        dirs = find_dist_dirs()
        if not dirs:
            return None, []
        if len(dirs) == 1:
            return dirs[0], dirs
        desktop = [d for d in dirs if "desktop" in str(d)]
        if desktop:
            return desktop[0], dirs
        return None, dirs
    p = Path(target).expanduser()
    if p.is_file():
        p = p.parent
        if p.name == "chunks":
            p = p.parent
    if not p.is_dir():
        return None, []
    return p, [p]


def collect_js(dist):
    """0.1.218: dist/index.js；0.1.219+: dist/index.js + dist/chunks/*.js"""
    out = []
    idx = dist / "index.js"
    if idx.is_file():
        out.append(idx)
    out += sorted((dist / "chunks").glob("*.js"))
    return out


def apply_one(n, texts):
    """texts: list[str]，就地改。返回 (changed_file_idx, error)。"""
    joined = "\n".join(texts)
    if PATCHES[n][1] in joined:
        return None, None

    if n == 1:
        cand = [i for i, t in enumerate(texts) if P1_OLD in t]
        if len(cand) != 1:
            return None, "第 1 处锚点出现在 %d 个文件（预期 1 个）" % len(cand)
        i = cand[0]
        if texts[i].count(P1_OLD) != 1:
            return None, "第 1 处锚点在 %s 里出现 %d 次（预期 1 次）" % (i, texts[i].count(P1_OLD))
        texts[i] = texts[i].replace(P1_OLD, P1_NEW, 1)
        return i, None

    if n == 2:
        cand = [i for i, t in enumerate(texts) if P2_OLD in t and P2_ANCHOR_FUNC in t]
        if len(cand) != 1:
            return None, "第 2 处锚点（闸门 + applyRanges）出现在 %d 个文件（预期 1 个）" % len(cand)
        i = cand[0]
        if texts[i].count(P2_OLD) != 1:
            return None, "第 2 处闸门出现 %d 次（预期 1 次）" % texts[i].count(P2_OLD)
        if texts[i].count(P2_ANCHOR_FUNC) != 1:
            return None, "applyRanges 出现 %d 次（预期 1 次）" % texts[i].count(P2_ANCHOR_FUNC)
        texts[i] = texts[i].replace(P2_OLD, P2_NEW, 1).replace(P2_ANCHOR_FUNC, P2_HELPER + P2_ANCHOR_FUNC, 1)
        return i, None

    if n == 3:
        cand = [i for i, t in enumerate(texts) if P3_PREFIX in t]
        if len(cand) != 1:
            return None, "第 3 处锚点出现在 %d 个文件（预期 1 个）" % len(cand)
        i = cand[0]
        if texts[i].count(P3_PREFIX) != 1:
            return None, "blocksUpsert 前缀出现 %d 次（预期 1 次）" % texts[i].count(P3_PREFIX)
        start = texts[i].index(P3_PREFIX)
        end = texts[i].index(";", start) + 1
        texts[i] = texts[i][:end] + P3_INJECT + texts[i][end:]
        return i, None

    if n == 4:
        if P2_MARK not in joined:
            return None, "第 4 处依赖第 2 处：请先打 --patch 2"
        cand = [i for i, t in enumerate(texts) if P4_OLD in t and P2_ANCHOR_FUNC in t]
        if len(cand) != 1:
            return None, "第 4 处锚点出现在 %d 个文件（预期 1 个）" % len(cand)
        i = cand[0]
        if texts[i].count(P4_OLD) != 1:
            return None, "第 4 处锚点出现 %d 次（预期 1 次）" % texts[i].count(P4_OLD)
        texts[i] = texts[i].replace(P2_ANCHOR_FUNC, P4_HELPER + P2_ANCHOR_FUNC, 1).replace(P4_OLD, P4_NEW, 1)
        return i, None

    return None, "未知补丁编号 %d" % n


def check_node(files):
    """node --check 每个改过的文件；node 不在就跳过。"""
    ok = True
    for f in files:
        try:
            r = subprocess.run(["node", "--check", str(f)], capture_output=True, text=True, timeout=60)
        except FileNotFoundError:
            print("[i] 没找到 node，跳过语法检查")
            return True
        except Exception as e:
            print("[i] node --check 跳过：%s" % e)
            return True
        if r.returncode != 0:
            ok = False
            print("[x] %s 语法不过：%s" % (f.name, (r.stderr or "").strip()[:200]))
    return ok


def main() -> int:
    ap = argparse.ArgumentParser(description="给 billion-context 打回合边界系列补丁（四处）")
    ap.add_argument("--patch", type=int, action="append", metavar="N",
                    help="只打指定编号（1/2/3/4），可重复；默认按 1→2→3→4 全打")
    ap.add_argument("--target", default=None, help="手动指定 billion-context 的 dist 目录（或里面的一个 js）")
    ap.add_argument("--backup-dir", default=None, help="手动指定备份目录")
    ap.add_argument("--dry-run", action="store_true", help="只检查，不写文件")
    ap.add_argument("--list", action="store_true", help="列出四处状态后退出")
    args = ap.parse_args()

    dist, dirs = resolve_dist(args.target)
    if dist is None:
        if dirs:
            print("[x] 找到多个 profile 的 dist，请用 --target 指定：")
            for d in dirs:
                print("    " + str(d))
        else:
            print("[x] 没找到 billion-context 的 dist 目录")
        return 1

    files = collect_js(dist)
    if not files:
        print("[x] %s 里没有 .js 可打" % dist)
        return 1
    texts = [f.read_text(encoding="utf-8", errors="strict") for f in files]
    joined = "\n".join(texts)
    print("[i] 目标：%s（%d 个 js）" % (dist, len(files)))

    if args.list:
        for n in sorted(PATCHES):
            print("    %d. %-40s %s" % (n, PATCHES[n][0], "已打" if PATCHES[n][1] in joined else "未打"))
        return 0

    order = args.patch or [1, 2, 3, 4]
    if any(n not in PATCHES for n in order):
        print("[x] --patch 只接受 1/2/3/4")
        return 1

    todo = [n for n in order if PATCHES[n][1] not in joined]
    if not todo:
        print("[=] 请求的补丁都已经在，无需重复。")
        return 0

    work = list(texts)
    for n in todo:
        _, err = apply_one(n, work)
        if err:
            print("[x] 第 %d 处检查失败：%s" % (n, err))
            print("    已中止，文件未写入。")
            return 1

    if args.dry_run:
        print("[=] dry-run：将打 " + "、".join("第%d处" % n for n in todo) + "（未写入）。")
        return 0

    # 备份：把整个 dist 的相关 js 拷到 backup dir
    if args.backup_dir:
        backup_dir = Path(args.backup_dir).expanduser()
    else:
        backup_dir = Path(__file__).resolve().parent.parent / "runtime" / "backup"
    backup_dir.mkdir(parents=True, exist_ok=True)
    stamp = time.strftime("%Y%m%d-%H%M%S")
    bk = backup_dir / ("bc-dist-%s" % stamp)
    bk.mkdir(parents=True, exist_ok=True)
    for f in files:
        rel = f.relative_to(dist)
        (bk / rel).parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(f, bk / rel)
    print("[+] 已备份 %d 个文件到 %s" % (len(files), bk))

    changed = []
    for f, old, new in zip(files, texts, work):
        if old != new:
            f.write_text(new, encoding="utf-8", newline="")
            changed.append(f)
            print("[+] 已写 %s（%d 字节）" % (f.name, len(new.encode("utf-8"))))

    for n in todo:
        print("[+] 已打第 %d 处：%s" % (n, PATCHES[n][0]))

    if not check_node(changed):
        print("[x] 语法检查失败；备份在 %s，可整目录拷回" % bk)
        return 1

    for m in (P1_MARK, P2_MARK, P3_MARK, P4_MARK):
        print("    %s 出现 %d 次" % (m, "\n".join(work).count(m)))
    print("[!] 需要完全退出 DSH 再打开，补丁才会生效。")
    return 0


if __name__ == "__main__":
    sys.exit(main())
