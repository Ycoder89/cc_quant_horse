@echo off
REM Register Windows scheduled tasks (run once as Administrator)
echo Registering Advisory scheduled tasks...

schtasks /create /tn "Advisory_Daily_Scan" ^
    /tr "D:\Python_Projects\cc_quant_horse\scripts\advisory_daily.bat" ^
    /sc weekly /d MON,TUE,WED,THU,FRI /st 16:30 ^
    /f

schtasks /create /tn "Advisory_Weekly_Report" ^
    /tr "D:\Python_Projects\cc_quant_horse\scripts\advisory_weekly.bat" ^
    /sc weekly /d FRI /st 17:00 ^
    /f

echo Done.
echo Verify with:
echo   schtasks /query /tn "Advisory_Daily_Scan" /fo LIST
echo   schtasks /query /tn "Advisory_Weekly_Report" /fo LIST
pause
