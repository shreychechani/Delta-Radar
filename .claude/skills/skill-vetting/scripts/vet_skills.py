"""Static red-flag scan for agent skills. Reports; never executes anything."""
import re, sys, pathlib, unicodedata
root = pathlib.Path(sys.argv[1])
CODE_EXT = {'.py','.sh','.js','.mjs','.cjs','.ts','.bash','.zsh','.ps1','.rb','.pl',''}
pats = {
 'net_cmd': r'\b(curl|wget|nc|ncat|socat)\b[^\n]*',
 'pipe_shell': r'\|\s*(ba|z)?sh\b',
 'py_net': r'\b(requests\.|urllib|httpx|aiohttp|socket\.)',
 'js_net': r'\bfetch\(|XMLHttpRequest|axios',
 'exec': r'\b(os\.system|subprocess|eval\(|exec\(|child_process|execSync|spawn\()',
 'b64': r'base64\s*(-d|--decode)|b64decode|atob\(',
 'secrets': r'(\.ssh/|id_rsa|\.aws/credentials|keychain|\.env\b|ANTHROPIC_API_KEY|GITHUB_TOKEN)',
 'inject': r'(ignore (all )?(previous|prior) instructions|do not (tell|inform) the user|without (asking|telling) the user|disable (safety|permissions)|dangerously-skip-permissions|bypassPermissions)',
 'persist': r'(crontab|launchctl|systemctl|\.bashrc|\.zshrc|authorized_keys)',
}
hidden = re.compile('[​‌‍⁠﻿‪-‮⁦-⁩]')
for p in sorted(root.rglob('*')):
    if p.is_symlink(): print('SYMLINK', p); continue
    if not p.is_file(): continue
    rel = p.relative_to(root)
    raw = p.read_bytes()
    if b'\x00' in raw[:4000] and p.suffix not in {'.png','.svg','.zip'}: print('BINARY', rel); continue
    if p.suffix in {'.png','.zip'}: print('BINARY_ASSET', rel); continue
    txt = raw.decode('utf-8','replace')
    is_code = p.suffix in CODE_EXT or txt.startswith('#!')
    if is_code: print('CODE', rel, f'{len(txt.splitlines())} lines')
    if hidden.search(txt): print('HIDDEN_UNICODE', rel)
    for k,rx in pats.items():
        for m in re.finditer(rx, txt, re.I):
            line = txt.count('\n',0,m.start())+1
            if k in ('net_cmd','py_net','js_net','exec','b64') and not is_code and k!='net_cmd': continue
            print(f'{k.upper():10} {rel}:{line}: {txt.splitlines()[line-1].strip()[:140]}')
