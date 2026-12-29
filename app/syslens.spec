# PyInstaller settings for SysLens.exe; run through build_exe.bat
import os
root = os.path.dirname(SPECPATH)
a = Analysis(
    [os.path.join(SPECPATH, "gui.py")],
    pathex=[SPECPATH, os.path.join(root, "dataset", "scripts")],
    datas=[(os.path.join(root, "eval", "prompts", "qwen3.5.txt"), "eval/prompts"),
           (os.path.join(SPECPATH, "sysmon-config.xml"), "."),
           (os.path.join(SPECPATH, "syslens.ico"), ".")],
    hiddenimports=["windows"],
)
pyz = PYZ(a.pure)
# a folder, not a single file: a single file unpacks itself to a temp folder first, which is unsafe as administrator
exe = EXE(pyz, a.scripts, [], exclude_binaries=True, name="SysLens", console=False, uac_admin=True,
          icon=os.path.join(SPECPATH, "syslens.ico"))
coll = COLLECT(exe, a.binaries, a.datas, name="SysLens")
