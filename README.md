# opendmr-flasher

Assistant web et CLI pour sauvegarder, flasher et mettre à jour un **Baofeng DM-32 / DM-32UV** avec le firmware [OpenDMR](https://github.com/va3bpf/OpenDMR).

## 🌐 Version en ligne (sans installation)
Accès direct depuis Chrome ou Edge : **https://sebradio.github.io/opendmr-flasher/**

## Fonctionnalités
- **Interface web locale** (`web_flasher.py` / `flasher_web.bat`) + mode console (`opendmr_flasher.py` / `flasher.bat`).
- **Connexion automatique au dépôt `va3bpf/OpenDMR`** : vérifie la dernière release GitHub, télécharge `OpenDMR-<version>.zip` et contrôle `SHA256SUMS.txt`.
- **Détection des ports COM** (repère les câbles CH340/FTDI et signale les clones PL2303 bloqués par Windows).
- **Backup complet guidé** (`program` ×2 + `data` ×2 avec vérification octet par octet) avant toute écriture.
- **Flash initial des deux fichiers** :
  - `opendmr.bin` → puce `program` à `0xC000` (sans toucher au bootloader)
  - `opendmr_data.bin` → puce `data` à `0x200000` (vocodeurs et accents)
- **Mises à jour futures en 1 clic** via `fw_update.py` (radio allumée sous OpenDMR).

## Prérequis
- Windows 10/11 avec **Python 3**
- `pyserial` (`python -m pip install pyserial pillow`)

## Lancement
Double-cliquez sur **`flasher_web.bat`** (ouvre automatiquement la page web locale) ou lancez :
```powershell
python -u web_flasher.py
```
