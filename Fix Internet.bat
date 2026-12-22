@echo off
rem Close Net Merger first. Puts the old Windows proxy setting back if it crashed.
"%LOCALAPPDATA%\Programs\NetMerger\NetMerger.exe" --restore
echo Done. Your old proxy setting is back.
pause
