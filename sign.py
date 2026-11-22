"""给 Windows 构建产物做 Authenticode 签名（Steam Boost Chain）。

用法：
  python sign.py dist/win64/steam-boost-chain.exe [...]
  或作为 build.py 的后置步骤调用 sign_exe()。

证书策略（与参考项目一致）：
- 若设置 SIGN_PFX 指向 .pfx 且 SIGN_PASSWORD 可用，用真实 CA 证书签名。
- 否则回退到自签名证书 signing/steam-boost-chain.pfx；不存在时用 PowerShell
  自动生成 CN=Steam Boost Chain 的代码签名证书并导出。
- 自签名证书仅用于开发/本地验证：Windows 根不受信任，仍会提示"未知发布者"。
  要消除提示需购买 CA 代码签名证书，通过 SIGN_PFX / SIGN_PASSWORD 注入。
"""
from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent

DEFAULT_PFX = ROOT / "signing" / "steam-boost-chain.pfx"
DEFAULT_PASSWORD = "steam-boost-chain-dev"
DEFAULT_TSA = "http://timestamp.digicert.com"


def find_signtool() -> Path | None:
    if os.environ.get("SIGNTOOL") and Path(os.environ["SIGNTOOL"]).exists():
        return Path(os.environ["SIGNTOOL"])
    bases = [
        Path(r"C:\Program Files (x86)\Windows Kits\10\bin"),
        Path(r"C:\Program Files\Windows Kits\10\bin"),
    ]
    found: list[Path] = []
    for base in bases:
        if not base.is_dir():
            continue
        for ver in sorted(base.iterdir(), reverse=True):
            for arch in ("x64", "x86"):
                p = ver / arch / "signtool.exe"
                if p.exists():
                    found.append(p)
    for p in found:
        if "x64" in str(p).lower():
            return p
    return found[0] if found else None


def ensure_self_signed_pfx(pfx: Path, password: str) -> None:
    if pfx.exists():
        return
    pfx.parent.mkdir(parents=True, exist_ok=True)
    ps = f"""
$ErrorActionPreference = 'Stop'
$existing = Get-ChildItem Cert:\\CurrentUser\\My | Where-Object {{ $_.Subject -eq 'CN=Steam Boost Chain,O=Steam Boost Chain,C=CN' }} | Select-Object -First 1
if ($existing) {{ $cert = $existing }} else {{
    $cert = New-SelfSignedCertificate `
        -Subject 'CN=Steam Boost Chain,O=Steam Boost Chain,C=CN' `
        -Type CodeSigningCert `
        -CertStoreLocation 'Cert:\\CurrentUser\\My' `
        -KeyUsage DigitalSignature `
        -KeySpec KeyExchange `
        -NotAfter (Get-Date).AddYears(10)
}}
$pwd = ConvertTo-SecureString -String '{password}' -Force -AsPlainText
Export-PfxCertificate -Cert $cert -FilePath '{pfx}' -Password $pwd | Out-Null
Write-Output ('self-signed cert exported -> ' + $pfx)
"""
    subprocess.check_call(
        ["powershell", "-NoProfile", "-ExecutionPolicy", "Bypass", "-Command", ps],
        shell=False,
    )


def sign_exe(exe: Path, pfx: Path | None = None, password: str | None = None,
             timestamp: bool = False) -> bool:
    signtool = find_signtool()
    if signtool is None:
        print("警告：未找到 signtool.exe，跳过签名（程序仍可正常运行）。", flush=True)
        return False
    if not exe.exists():
        print(f"警告：待签名文件不存在：{exe}", flush=True)
        return False

    env_pfx = os.environ.get("SIGN_PFX")
    if env_pfx and Path(env_pfx).exists():
        pfx = Path(env_pfx)
        password = os.environ.get("SIGN_PASSWORD", "")
        print(f"使用环境变量指定的证书签名：{pfx}", flush=True)
    else:
        pfx = pfx or DEFAULT_PFX
        password = password or DEFAULT_PASSWORD
        ensure_self_signed_pfx(pfx, password)
        print(f"使用自签名证书签名：{pfx}", flush=True)

    cmd = [str(signtool), "sign", "/fd", "SHA256", "/f", str(pfx), "/p", password]
    if timestamp:
        cmd += ["/tr", DEFAULT_TSA, "/td", "SHA256"]
    cmd.append(str(exe))
    try:
        subprocess.check_call(cmd)
    except subprocess.CalledProcessError as exc:
        print(f"签名失败（退出码 {exc.returncode}）。", flush=True)
        return False

    verify = subprocess.run([str(signtool), "verify", "/pa", str(exe)],
                            capture_output=True, text=True)
    out = ((verify.stdout or "") + (verify.stderr or ""))
    if verify.returncode == 0:
        print(f"签名校验通过（受信任）：{exe}", flush=True)
        return True
    flat = " ".join(out.split())
    if ("root certificate which is not trusted" in flat
            or "untrusted" in flat.lower()
            or "自签名" in flat):
        print("签名已写入；自签名证书根不受系统信任（预期内）。", flush=True)
        return True
    if "no signature" in flat.lower() or "not signed" in flat.lower():
        print("签名校验未通过：文件未签名。", out, flush=True)
        return False
    print("签名校验结果：", out.strip()[:400], flush=True)
    return True


if __name__ == "__main__":
    targets = [Path(a) for a in sys.argv[1:]] or [ROOT / "dist/win64/steam-boost-chain.exe"]
    ts = os.environ.get("SIGN_TIMESTAMP", "").lower() in ("1", "true", "yes")
    ok = True
    for t in targets:
        ok = sign_exe(t, timestamp=ts) and ok
    sys.exit(0 if ok else 1)
