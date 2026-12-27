#!/usr/bin/env python3
"""日常栈设计规范 · 自动守卫（v1.6）

把 DESIGN.md 的硬约束变成提交/CI 时自动执行的检查，不依赖人「记得去看规范」。
纯 Python 标准库，无需安装任何依赖。

用法：
  python3 tools/guard.py <目标目录>              # 扫描业务项目
  python3 tools/guard.py <目标目录> --strict     # WARN 也算失败
  python3 tools/guard.py <目标目录> --json       # 机器可读输出（CI）
  python3 tools/guard.py --install-hook <仓库>   # 装 pre-commit 钩子（幂等）

分级：
  ERROR —— 明确违规，直接阻断（exit 1）
  WARN  —— 建议收敛，默认不阻断（--strict 下阻断）

豁免：目标目录根下的 .design-ignore（gitignore 风格简单模式）可逐路径豁免
第三方模板 / 构建产物；不写则行为与 v1.5 完全一致。
"""

import argparse
import fnmatch
import json
import re
import subprocess
import sys
from pathlib import Path

# 设计规范本体色板（复制这些值 = 没走 var(--*)，见 DESIGN.md §9 / USAGE.md §9）
TOKEN_HEX = {
    '#e9dfcc', '#fffdfa', '#29251f', '#5f594f', '#c6b9a1',
    '#4d3045', '#e8dfe5', '#a5543a', '#f3dfd6', '#627a67',
    '#dfe8df', '#a57c45', '#eee2ce', '#b44d43', '#f5dcd8',
    '#477358', '#ded3c1', '#f3ecdd', '#d8cebc', '#92748a',
}
PURE_BG = {'#fff', '#ffffff', '#000', '#000000'}
DEFAULT_EXCLUDE = {'.git', '.workbuddy', 'node_modules', 'fonts', '__pycache__', '.venv'}
# 规范本体不参与检查（它们本来就定义了 token 与基类）
SELF_FILES = {'tokens.css', 'base.css', 'fonts.css', 'favicon.svg', 'site.css'}
# 守卫脚本自身含 <style> 正则与禁用词示例，不作为 UI 扫描
GUARD_FILES = {'guard.py', 'design_guard.py'}

HEX_RE = re.compile(r'#[0-9a-fA-F]{3,8}\b')
# 全透明色（#RGB0 / #RRGGBB00）只是透明，不是「颜色」，不算硬编码色值（G6）
def is_transparent_hex(hx):
    h = hx[1:]
    return (len(h) == 4 and h[3] == '0') or (len(h) == 8 and h[6:] == '00')

# 胶囊圆角 99 / 999 / 9999px 语义等价，直角 0px 也不属非体系圆角
ALLOWED_RADII = {'22px', '12px', '11px', '99px', '999px', '9999px', '13px', '0px'}
SVG_BLOCK_RE = re.compile(r'<svg\b.*?</svg>', re.S | re.I)
DATA_URI_RE = re.compile(r'data:image/svg\+xml,[^\s"\'<>]+', re.I)
THEME_META_RE = re.compile(r'<meta\s+[^>]*name=["\']theme-color["\'][^>]*>', re.I)
# 单文件内联站把规范本体 tokens/fonts/base.css 直接嵌进 <style>（build.py 拼接）。
# SELF_FILES 只按文件名豁免，内联后会被当成业务样式误报，故按头部标记整段剔除（保留行号）。
DS_INLINE_RE = re.compile(
    r'/\*\s*=+\s*\n\s*日常栈设计规范 · (?:tokens|fonts|base)\.css\n.*?(?=/\*\s*=+\s*\n|\Z)',
    re.S,
)


def _blank_keep_lines(m):
    """把命中内容替换成等长空白但保留换行，确保行号与原始文件一致。"""
    return re.sub(r'[^\n]', ' ', m.group())


def strip_scaffolding(text):
    """剔除不该算「硬编码色值」的部分：规范本体内联块、注释、内联 SVG、favicon data URI、theme-color meta。"""
    text = DS_INLINE_RE.sub(_blank_keep_lines, text)
    text = re.sub(r'/\*.*?\*/', _blank_keep_lines, text, flags=re.S)
    text = re.sub(r'<!--.*?-->', _blank_keep_lines, text, flags=re.S)
    text = SVG_BLOCK_RE.sub(_blank_keep_lines, text)
    text = DATA_URI_RE.sub(_blank_keep_lines, text)
    text = THEME_META_RE.sub(_blank_keep_lines, text)
    return text


def load_ignore(root):
    """读取 <root>/.design-ignore（gitignore 风格简单模式），返回模式列表。"""
    p = Path(root) / '.design-ignore'
    if not p.is_file():
        return []
    pats = []
    for line in p.read_text(encoding='utf-8', errors='ignore').splitlines():
        line = line.strip()
        if not line or line.startswith('#'):
            continue
        pats.append(line.lstrip('/').rstrip('/'))
    return pats


def is_ignored(rel_posix, pats):
    """判断相对路径（POSIX）是否命中豁免模式。含 '/' 的按路径匹配，否则按任意层级名称匹配。"""
    if not pats:
        return False
    parts = rel_posix.split('/')
    for pat in pats:
        if '/' in pat:
            if (rel_posix == pat or rel_posix.startswith(pat + '/')
                    or fnmatch.fnmatch(rel_posix, pat)
                    or fnmatch.fnmatch(rel_posix, pat + '/**')):
                return True
        elif any(fnmatch.fnmatch(part, pat) for part in parts):
            return True
    return False


def iter_files(root, exclude, ignore=()):
    for p in sorted(root.rglob('*')):
        if not p.is_file() or p.suffix.lower() not in {'.html', '.htm', '.css'}:
            continue
        rel = p.relative_to(root)
        if any(part in exclude for part in rel.parts):
            continue
        if is_ignored(rel.as_posix(), ignore):
            continue
        if p.name in SELF_FILES or p.name in GUARD_FILES:
            continue
        yield p


def add(issues, level, path, line, code, msg):
    issues.append({'level': level, 'file': str(path), 'line': line, 'code': code, 'msg': msg})


def check_html(path, text, issues):
    rel = str(path)
    # 纯跳转页（如规范仓库根 index.html → site/）不承载 UI，豁免
    if re.search(r'http-equiv=["\']refresh["\']', text, re.I):
        return
    # G1 必引 tokens.css + base.css
    for core in ('tokens.css', 'base.css'):
        if core not in text:
            add(issues, 'ERROR', rel, 0, 'G1', f'未引入 {core}（§9 落地方式第一步）')
    # G2 favicon 声明
    if 'rel="icon"' not in text and "rel='icon'" not in text:
        add(issues, 'ERROR', rel, 0, 'G2', '缺少 <link rel="icon"> 声明（§5.11，否则标签页显示默认地球）')
    else:
        # G3 相对路径 favicon 文件是否存在（data URI 跳过）
        m = re.search(r'<link\b[^>]*rel=["\']icon["\'][^>]*>', text, re.I)
        if m:
            href = re.search(r'href=["\']([^"\']+)["\']', m.group(), re.I)
            if href and not href.group(1).startswith(('data:', 'http://', 'https://', '/')):
                target = (path.parent / href.group(1)).resolve()
                if not target.exists():
                    add(issues, 'ERROR', rel, 0, 'G3', f'favicon 文件不存在：{href.group(1)}')
    # G9 主题清单 ↔ 映射一致性（仅当页面自带主题切换时）
    if 'THEMES' in text and 'THEME_COLOR_MAP' in text:
        lst = re.search(r'const\s+THEMES\s*=\s*\[([^\]]*)\]', text)
        mp = re.search(r'const\s+THEME_COLOR_MAP\s*=\s*\{([^}]*)\}', text, re.S)
        if lst and mp:
            themes = set(re.findall(r"['\"]([^'\"]+)['\"]", lst.group(1)))
            mapped = set(re.findall(r"['\"]([^'\"]+)['\"]\s*:", mp.group(1)))
            if themes != mapped:
                add(issues, 'ERROR', rel, 0, 'G9',
                    f'主题清单 ↔ meta theme-color 映射不一致：缺 {sorted(themes - mapped)} / 多余 {sorted(mapped - themes)}（§5.13）')


# CSS 自定义属性定义行（--plum: #4d3045）——这是「定义 token」，不是「复制粘贴」
CUSTOM_PROP_DEF = re.compile(r'^\s*--[\w-]+\s*:')


def check_styles(text, path, issues, line_offset=0, display_path=None):
    cleaned = strip_scaffolding(text)
    lines = cleaned.splitlines()
    shown = str(display_path or path)
    for lineno, line in enumerate(lines, 1):
        real_line = lineno + line_offset
        is_token_def = bool(CUSTOM_PROP_DEF.match(line))
        # 硬编码色值（token 定义行豁免，那是 :root 里合法的定义处）
        if not is_token_def:
            for m in HEX_RE.finditer(line):
                hx = m.group().lower()
                if is_transparent_hex(hx):
                    continue
                if hx in TOKEN_HEX:
                    add(issues, 'ERROR', shown, real_line, 'G4',
                        f'复制了规范色值 {hx}，应改 var(--*)（§9：不要复制粘贴色值）')
                elif re.search(r'(?:background|background-color)\s*:[^;]*' + re.escape(hx), line, re.I) and hx in PURE_BG:
                    add(issues, 'ERROR', shown, real_line, 'G5',
                        f'用纯黑/纯白 {hx} 做背景（§8 禁止）')
                else:
                    add(issues, 'WARN', shown, real_line, 'G6',
                        f'硬编码色值 {hx}，优先 var(--*)')
        # 玻璃拟态
        if 'backdrop-filter' in line:
            add(issues, 'ERROR', shown, real_line, 'G7', '玻璃拟态 backdrop-filter（§8 禁止）')
        # 三层以上阴影：先剥掉 rgba()/rgb()/hsl() 参数内的逗号，避免误判单层阴影
        sm = re.search(r'box-shadow\s*:\s*([^;]+)', line, re.I)
        if sm and re.sub(r'(?:rgba?|hsla?)\([^)]*\)', '', sm.group(1), flags=re.I).count(',') >= 2:
            add(issues, 'ERROR', shown, real_line, 'G8', '三层以上阴影（§8 禁止，只允许一层 var(--shadow)）')
        # 非标准圆角 / 字号（WARN）
        rm = re.search(r'border-radius\s*:\s*([^;]+)', line, re.I)
        if rm and 'var(' not in rm.group(1):
            vals = re.findall(r'\d+(?:\.\d+)?px', rm.group(1))
            bad = [v for v in vals if v not in ALLOWED_RADII]
            if bad:
                add(issues, 'WARN', shown, real_line, 'W1',
                    f'圆角 {"/".join(bad)} 不在 22/12/11/99（品牌标记 13px）体系（§3.1），或改用 var(--radius*)')
        fm = re.search(r'font-size\s*:\s*([^;]+)', line, re.I)
        if fm and 'var(' not in fm.group(1):
            vals = re.findall(r'(\d+(?:\.\d+)?)px', fm.group(1))
            bad = [v for v in vals if v not in ('10', '11', '12', '13', '15', '16', '20', '24', '34', '42', '44', '48')]
            if bad:
                add(issues, 'WARN', shown, real_line, 'W2',
                    f'字号 {"px/".join(bad)}px 不在字号阶梯（§2.2），或改用 var(--fs-*)')


# Python 内联模板：三引号 CSS 常量（如 ADMIN_CSS = """..."""）
PY_CSS_CONST_RE = re.compile(r'^[A-Z][A-Z0-9_]*\s*=\s*"""(.*?)"""', re.M | re.S)


def check_file(p, issues, only_lines=None):
    """only_lines: 行号集合，给定时只报落在该集合内的 issue（渐进接入 --changed 用）。"""
    before = len(issues)
    text = p.read_text(encoding='utf-8', errors='ignore')
    if p.suffix.lower() in {'.html', '.htm'}:
        check_html(p, text, issues)
        for blk in re.finditer(r'<style\b[^>]*>(.*?)</style>', text, re.S | re.I):
            offset = text[:blk.start(1)].count('\n')
            check_styles(blk.group(1), p, issues, line_offset=offset)
    elif p.suffix.lower() == '.py':
        # 老项目的 UI 常内嵌在 Python 字符串常量里（如 FrameStory 的 ADMIN_CSS）
        for m in PY_CSS_CONST_RE.finditer(text):
            css = m.group(1)
            if not re.search(r'[.#a-zA-Z][^{]*\{[^}]*:', css):
                continue  # 不是 CSS 块，跳过普通文档字符串
            offset = text[:m.start(1)].count('\n')
            check_styles(css, p, issues, line_offset=offset)
        for blk in re.finditer(r'<style\b[^>]*>(.*?)</style>', text, re.S | re.I):
            offset = text[:blk.start(1)].count('\n')
            check_styles(blk.group(1), p, issues, line_offset=offset)
    elif p.suffix.lower() == '.css':
        check_styles(text, p, issues)
    # 其它文件（.md 规范条文、.svg、.json 等）不扫，避免把禁用词列举误判成违规代码
    if only_lines is not None:
        # 整页级 issue（line==0，如 G1/G2/G9）只在改动触及 <head>/<html> 骨架时保留：
        # 新增整页会命中；给历史页面补一行 favicon/改正文则不翻老账（渐进接入）。
        lines = text.splitlines()
        head_touched = any(
            1 <= n <= len(lines) and ('<head' in lines[n - 1] or '<html' in lines[n - 1])
            for n in only_lines
        )
        issues[:] = issues[:before] + [i for i in issues[before:]
                                       if i['line'] in only_lines
                                       or (i['line'] == 0 and head_touched)]


def scan(root, exclude):
    issues = []
    ignore = load_ignore(root) if root.is_dir() else []
    if root.is_file():
        files = [root]
    else:
        files = list(iter_files(root, exclude, ignore))
    for p in files:
        check_file(p, issues)
    return issues, len(files)


HUNK_RE = re.compile(r'^@@ -\d+(?:,\d+)? \+(\d+)(?:,(\d+))? @@')


def staged_changes(repo):
    """取本次 commit 暂存的新增/修改文件及其新增行号（供 pre-commit 行级渐进接入）。"""
    r = subprocess.run(['git', 'diff', '--cached', '-U0', '--diff-filter=ACMR'],
                       cwd=repo, capture_output=True, text=True)
    if r.returncode != 0:
        return None
    changes = {}
    cur = None
    new_line = 0
    for line in r.stdout.splitlines():
        if line.startswith('+++ b/'):
            cur = (repo / line[6:]).resolve()
            if cur.suffix.lower() not in {'.html', '.htm', '.css', '.py'} or cur.name in SELF_FILES or cur.name in GUARD_FILES:
                cur = None
            else:
                changes[cur] = set()
        elif line.startswith('@@') and cur is not None:
            m = HUNK_RE.match(line)
            if m:
                new_line = int(m.group(1))
        elif cur is not None and line.startswith('+') and not line.startswith('+++'):
            changes[cur].add(new_line)
            new_line += 1
        elif cur is not None and line.startswith(' '):
            new_line += 1
    return changes


def install_hook(repo, full=False):
    repo = Path(repo).resolve()
    git_dir = repo / '.git'
    if not git_dir.exists():
        print(f'不是 git 仓库：{repo}', file=sys.stderr)
        return 1
    hook = git_dir / 'hooks' / 'pre-commit'
    hook.parent.mkdir(parents=True, exist_ok=True)
    # 默认 --changed：只检本次提交改动的文件，老代码不阻断（渐进接入）；--full 全仓
    mode = '"$(git rev-parse --show-toplevel)"' if full else '--changed'
    script = (
        '#!/bin/sh\n'
        '# 日常栈设计规范守卫（由 design-system/tools/guard.py --install-hook 安装）\n'
        'GUARD="'
        + str(Path(__file__).resolve())
        + '"\n'
        'if [ -f "$GUARD" ]; then\n'
        f'  python3 "$GUARD" {mode} || {{\n'
        '    echo "↑ 日常栈设计规范检查未通过：先按上面 ERROR 项修正（见 DESIGN.md / USAGE.md）"\n'
        '    exit 1\n'
        '  }\n'
        'fi\n'
    )
    if hook.exists() and '日常栈设计规范守卫' not in hook.read_text(encoding='utf-8', errors='ignore'):
        print(f'警告：{hook} 已有其他钩子，未覆盖；请手动合并上述检查。', file=sys.stderr)
        return 1
    hook.write_text(script, encoding='utf-8')
    hook.chmod(0o755)
    print(f'✓ 已安装 pre-commit 守卫：{hook}')
    return 0


def main():
    ap = argparse.ArgumentParser(description='日常栈设计规范自动守卫')
    ap.add_argument('path', nargs='?', default='.', help='要扫描的项目目录')
    ap.add_argument('--strict', action='store_true', help='WARN 也视为失败')
    ap.add_argument('--json', action='store_true', help='输出 JSON')
    ap.add_argument('--exclude', action='append', default=[], help='额外排除的目录名（可重复）')
    ap.add_argument('--install-hook', metavar='REPO', help='给指定 git 仓库安装 pre-commit 钩子（默认只检本次改动）')
    ap.add_argument('--full', action='store_true', help='配合 --install-hook：改为每次全仓扫描；或配合 --changed 全量')
    ap.add_argument('--changed', action='store_true', help='只扫本次 git 暂存的新增/修改 html/css（渐进接入用）')
    args = ap.parse_args()

    if args.install_hook:
        return install_hook(args.install_hook, full=args.full)

    if args.changed:
        cwd = Path.cwd().resolve()
        changes = staged_changes(cwd)
        if changes is None:
            print('当前目录不是 git 仓库，--changed 不可用', file=sys.stderr)
            return 2
        ignore = load_ignore(cwd)
        issues = []
        kept = 0
        for p, lines in changes.items():
            try:
                rel = p.relative_to(cwd).as_posix()
            except ValueError:
                rel = ''
            if is_ignored(rel, ignore):
                continue
            kept += 1
            check_file(p, issues, only_lines=lines)
        nfiles = kept
    else:
        root = Path(args.path).resolve()
        if not root.exists():
            print(f'路径不存在：{root}', file=sys.stderr)
            return 2
        exclude = DEFAULT_EXCLUDE | set(args.exclude)
        issues, nfiles = scan(root, exclude)
    errors = [i for i in issues if i['level'] == 'ERROR']
    warns = [i for i in issues if i['level'] == 'WARN']

    if args.json:
        print(json.dumps({'files': nfiles, 'errors': len(errors), 'warnings': len(warns),
                          'issues': issues}, ensure_ascii=False, indent=2))
    else:
        for lv in ('ERROR', 'WARN'):
            group = [i for i in issues if i['level'] == lv]
            if group:
                print(f'--- {lv} ({len(group)}) ---')
                for i in group:
                    loc = f'{i["file"]}:{i["line"]}' if i['line'] else i['file']
                    print(f'  [{i["code"]}] {loc}  {i["msg"]}')
        status = '✗ 未通过' if (errors or (args.strict and warns)) else '✓ 通过'
        print(f'{status} · 扫描 {nfiles} 个文件 · {len(errors)} ERROR / {len(warns)} WARN')

    return 1 if (errors or (args.strict and warns)) else 0


if __name__ == '__main__':
    sys.exit(main())
