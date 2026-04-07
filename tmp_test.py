import subprocess, sys
result = subprocess.run(
    [r"C:\ProgramData\anaconda3\envs\quant_trading\python.exe",
     "-m", "pytest",
     "tests/test_session_equity_persistence.py",
     "-v", "--tb=short"],
    capture_output=True, text=True,
    cwd=r"D:\Python_Projects\cc_quant_horse"
)
print(result.stdout[-3000:] if len(result.stdout) > 3000 else result.stdout)
if result.stderr:
    print("STDERR:", result.stderr[-1000:])
