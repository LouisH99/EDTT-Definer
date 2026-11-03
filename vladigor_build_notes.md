
## WSL:
rsync -avlP --exclude=venv /srv/elite/EDTT-Definer/ /mnt/d/Temp/EDTT-Definer/

## Powershell:
cd D:\Temp\EDTT-Definer\
py  -m venv venv
powershell -ExecutionPolicy Bypass -File .\build.ps1 -Name "EDTT-Definer-maps"
