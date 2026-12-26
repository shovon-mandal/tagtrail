"""
TagTrail - reliable Chrome start for the one-time Google login.

GoogleFindMyTools' own create_driver() often fails on Windows because:
  - it does not look in C:\\Users\\<you>\\AppData\\Local\\Google\\Chrome (per-user installs),
  - it does not tell undetected-chromedriver which Chrome version is installed,
    so a ChromeDriver for a different version gets downloaded.
TagTrail replaces it with this version (see collector.py -> patch_chrome()).

Self-test:   python chrome_fix.py
Custom path: set TAGTRAIL_CHROME=C:\\path\\to\\chrome.exe
"""
import os
import re
import shutil
import subprocess


def find_chrome():
    env = os.environ.get("TAGTRAIL_CHROME", "").strip('" ')
    if env and os.path.exists(env):
        return env
    if os.name == "nt":
        for var in ("PROGRAMFILES", "PROGRAMFILES(X86)", "PROGRAMW6432", "LOCALAPPDATA"):
            base = os.environ.get(var)
            if base:
                p = os.path.join(base, "Google", "Chrome", "Application", "chrome.exe")
                if os.path.exists(p):
                    return p
        try:
            import winreg
            for root in (winreg.HKEY_CURRENT_USER, winreg.HKEY_LOCAL_MACHINE):
                try:
                    with winreg.OpenKey(root, r"SOFTWARE\Microsoft\Windows\CurrentVersion\App Paths\chrome.exe") as k:
                        p = winreg.QueryValue(k, None)
                        if p and os.path.exists(p.strip('"')):
                            return p.strip('"')
                except OSError:
                    pass
        except ImportError:
            pass
        return shutil.which("chrome")
    mac = "/Applications/Google Chrome.app/Contents/MacOS/Google Chrome"
    if os.path.exists(mac):
        return mac
    for name in ("google-chrome", "google-chrome-stable", "chromium", "chromium-browser"):
        p = shutil.which(name)
        if p:
            return p
    return None


def chrome_major(path):
    """Major version of the installed Chrome, e.g. 131. None if unknown."""
    try:
        if os.name == "nt":
            # Chrome keeps a folder named after its version next to chrome.exe
            folder = os.path.dirname(path)
            versions = [d for d in os.listdir(folder) if re.fullmatch(r"\d+\.\d+\.\d+\.\d+", d)]
            if versions:
                return max(int(v.split(".")[0]) for v in versions)
            import winreg
            for root in (winreg.HKEY_CURRENT_USER, winreg.HKEY_LOCAL_MACHINE):
                try:
                    with winreg.OpenKey(root, r"Software\Google\Chrome\BLBeacon") as k:
                        return int(winreg.QueryValueEx(k, "version")[0].split(".")[0])
                except OSError:
                    pass
        else:
            out = subprocess.run([path, "--version"], capture_output=True, text=True, timeout=15).stdout
            m = re.search(r"(\d+)\.\d+", out)
            if m:
                return int(m.group(1))
    except Exception:
        pass
    return None


def create_driver():
    import undetected_chromedriver as uc

    path = find_chrome()
    if not path:
        raise RuntimeError(
            "Google Chrome is not installed (or could not be found).\n"
            "Install it from https://www.google.com/chrome/ and run TagTrail again.\n"
            "If Chrome is installed in an unusual place, set TAGTRAIL_CHROME to the full path of chrome.exe.")
    major = chrome_major(path)
    print(f"[TagTrail] Using Chrome {major or '(unknown version)'} at {path}")

    errors = []
    for version in dict.fromkeys([major, None]):   # try the exact version first, then let the library decide
        try:
            opts = uc.ChromeOptions()
            opts.add_argument("--start-maximized")
            opts.add_argument("--no-first-run")
            driver = uc.Chrome(options=opts, browser_executable_path=path, version_main=version)
            print("[TagTrail] Chrome started. Please sign in to your Google account in that window.")
            return driver
        except Exception as e:
            first_line = str(e).strip().splitlines()[0] if str(e).strip() else type(e).__name__
            errors.append(f"version_main={version}: {first_line}")
            print(f"[TagTrail] Chrome start failed ({errors[-1]})")
    raise RuntimeError("Could not start Chrome for the Google login.\n  " + "\n  ".join(errors) +
                       "\nTry: update Chrome (chrome://settings/help), close all Chrome windows, and run again.")


if __name__ == "__main__":
    p = find_chrome()
    print("Chrome path   :", p)
    print("Chrome version:", chrome_major(p) if p else None)
    if p:
        d = create_driver()
        d.get("https://www.google.com")
        input("Chrome opened correctly. Press Enter to close it...")
        d.quit()
