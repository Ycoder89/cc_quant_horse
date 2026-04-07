@echo off
cd /d "D:\python_projects\cc_quant_horse"

echo === cc_quant_horse Paper Trading ===
echo Starting 10 terminals, interval 5s
echo.
echo Starting T1 (orb_tsla)...
start "T1 orb_tsla" cmd /k ""C:\ProgramData\anaconda3\envs\quant_trading\python.exe" run_live.py --strategy orb_tsla --client-id 1"
timeout /t 5 /nobreak >nul

echo Starting T2 (vwap_revert_opt)...
start "T2 vwap_revert_opt" cmd /k ""C:\ProgramData\anaconda3\envs\quant_trading\python.exe" run_live.py --strategy vwap_revert_opt --client-id 2 --symbol MES"
timeout /t 5 /nobreak >nul

echo Starting T3 (swing_revert)...
start "T3 swing_revert" cmd /k ""C:\ProgramData\anaconda3\envs\quant_trading\python.exe" run_live.py --strategy swing_revert --client-id 3"
timeout /t 5 /nobreak >nul

echo Starting T4 (vix_reversion)...
start "T4 vix_reversion" cmd /k ""C:\ProgramData\anaconda3\envs\quant_trading\python.exe" run_live.py --strategy vix_reversion --client-id 4"
timeout /t 5 /nobreak >nul

echo Starting T5 (trend_momentum)...
start "T5 trend_momentum" cmd /k ""C:\ProgramData\anaconda3\envs\quant_trading\python.exe" run_live.py --strategy trend_momentum --client-id 5"
timeout /t 5 /nobreak >nul

echo Starting T6 (high_52w)...
start "T6 high_52w" cmd /k ""C:\ProgramData\anaconda3\envs\quant_trading\python.exe" run_live.py --strategy high_52w --client-id 6"
timeout /t 5 /nobreak >nul

echo Starting T7 (trend_continuation_tsla)...
start "T7 trend_continuation_tsla" cmd /k ""C:\ProgramData\anaconda3\envs\quant_trading\python.exe" run_live.py --strategy trend_continuation_tsla --client-id 7"
timeout /t 5 /nobreak >nul

echo Starting T8 (vrs)...
start "T8 vrs" cmd /k ""C:\ProgramData\anaconda3\envs\quant_trading\python.exe" run_live.py --strategy vrs --client-id 8"
timeout /t 5 /nobreak >nul

echo Starting T9 (swing_trend)...
start "T9 swing_trend" cmd /k ""C:\ProgramData\anaconda3\envs\quant_trading\python.exe" run_live.py --strategy swing_trend --client-id 9"
timeout /t 5 /nobreak >nul

echo Starting T10 (trend_continuation_amd)...
start "T10 trend_continuation_amd" cmd /k ""C:\ProgramData\anaconda3\envs\quant_trading\python.exe" run_live.py --strategy trend_continuation_amd --client-id 10"

echo.
echo === All 10 terminals started ===
echo Close each terminal window to stop the strategy
echo Press any key to close this launcher...
pause >nul
