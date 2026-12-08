# Etykietelina

Prosta, przenośna (*portable*) aplikacja dla systemu Windows do łączenia etykiet przewoźników (Orlen Paczka, InPost, Packeta, DPD, DHL, Poczta Polska itp.) w jeden zoptymalizowany plik PDF w formacie A4.

## Możliwości

- **Automatyczne kadrowanie** — wykrywa rzeczywisty obszar etykiety na stronie (usuwa puste białe marginesy, np. w etykietach Orlen Paczka zajmujących 1/4 strony A4).
- **Skalowanie dużych etykiet A4** — etykiety zajmujące całą stronę A4 (np. podwójne etykiety InPost + Packeta) są automatycznie zmniejszane do **1/2 strony A4 (A5)** (z możliwością przełączenia na **1/4 strony (A6)**).
- **Optymalne upakowanie 2D (MaxRects)** — automatycznie dobiera kolejność i obrót o 90°, aby zmieścić wszystkie etykiety na minimalnej liczbie stron A4 (np. 4× 1/4 strony + 1× pełna A4 → 2 strony A4; 2× 1/4 + 1× pełna A4 → 1 strona A4).
- **100% jakość wektorowa** — kody kreskowe i teksty są kopiowane wektorowo bez straty ostrości.
- **Minimalistyczny interfejs** — obsługa przeciągania plików/folderów (*Drag & Drop*), podgląd wykrytych typów etykiet i liczby wynikowych stron przed zapisem, opcjonalne linie cięcia.
- **Portable** — pojedynczy plik `dist/Etykietelina.exe` działający bez instalacji Pythona ani dodatkowych paczek.

## Użycie (wersja portable)

1. Uruchom `dist\Etykietelina.exe` (możesz też przeciągnąć pliki PDF bezpośrednio na ikonę programu).
2. Przeciągnij pliki PDF do okna aplikacji lub kliknij **+ Dodaj pliki PDF**.
3. Kliknij **Połącz i zapisz PDF** i wybierz miejsce zapisu.

Możliwe jest też uruchomienie z wiersza poleceń:

```powershell
.\dist\Etykietelina.exe -o wynik.pdf etykieta1.pdf etykieta2.pdf
```

## Budowanie ze źródeł

```powershell
python -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements.txt pyinstaller pytest
.\.venv\Scripts\python.exe -m pytest -v
.\.venv\Scripts\python.exe build_portable.py
```
