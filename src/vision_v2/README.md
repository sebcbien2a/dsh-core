# DSH-Core — Bac à sable Vision v2 hybride (`src/vision_v2/`)

Module strictement **hors-sol** dans `A:\dsh-core\` : ne touche jamais `A:\apd-compta\` (v1 gelée en production).

## Modes de routage (`--mode`)
- **`hybrid`** *(défaut recommandé ROG Flow)* :
  1. Pré-vol PyMuPDF (`0,00 $`, < 50 ms) si PDF texte natif propre + cohérence arithmétique `HT + TVA == TTC` + confiance ≥ `0,80`.
  2. Sinon routage LiteLLM **`role-vision-fast`** (`Qwen4-35B-A3B`, ~0,06 $/M).
  3. Escalade automatique vers **`role-vision`** (`MiMo-V2.6-Pro`, ~0,43 $/M) si confiance < `0,80`, incohérence `HT + TVA != TTC`, champs critiques manquants ou image floue.
- **`cloud_fast`** : PyMuPDF + LiteLLM `role-vision-fast` (`Qwen4-35B-A3B`).
- **`cloud_quality`** : PyMuPDF + LiteLLM `role-vision` (`MiMo-V2.6-Pro`).
- **`local`** : chaîne souveraine `PyMuPDF` + `Docling` (si installé) + ancre `PaddleOCR-VL-1.8` + `NuExtract3` (Ollama), avec détection automatique de disponibilité pour ne jamais saturer les 8 Go VRAM du ROG Flow.

## Commandes rapides
```powershell
# Vérifier les moteurs locaux disponibles
.\.venv-v3\Scripts\python.exe -m src.vision_v2.cli --capabilities

# Analyser un document en mode hybride
.\.venv-v3\Scripts\python.exe -m src.vision_v2.cli mon_document.pdf --mode hybrid

# Lancer le benchmark comparatif hors-sol
.\.venv-v3\Scripts\python.exe -m src.vision_v2.benchmark
```
