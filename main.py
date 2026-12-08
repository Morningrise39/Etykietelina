"""Entry point for Etykietelina (GUI + optional CLI / Explorer drag-onto-EXE)."""

from __future__ import annotations

import argparse
import sys
from pathlib import Path


def _parse_args(argv: list[str]) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        prog="Etykietelina",
        description="Łączenie etykiet PDF przewoźników w jeden optymalny plik A4.",
    )
    parser.add_argument(
        "files",
        nargs="*",
        help="Wejściowe pliki PDF (otwiera GUI z załadowanymi plikami lub zapisuje przy --output).",
    )
    parser.add_argument(
        "-o",
        "--output",
        help="Ścieżka wyjściowego pliku PDF (uruchamia tryb bez GUI).",
    )
    parser.add_argument(
        "--large-mode",
        choices=("half", "quarter"),
        default="half",
        help="Skalowanie dużych etykiet A4: 'half' (1/2 strony, domyślnie) lub 'quarter' (1/4 strony).",
    )
    parser.add_argument(
        "--cut-lines",
        action="store_true",
        help="Rysuj delikatne przerywane linie cięcia wokół etykiet.",
    )
    return parser.parse_args(argv)


def main(argv: list[str] | None = None) -> int:
    args = _parse_args(sys.argv[1:] if argv is None else argv)

    if args.output:
        from etykietelina.engine import MergeOptions, merge_pdfs

        opts = MergeOptions(
            large_label_mode=args.large_mode,
            draw_cut_lines=args.cut_lines,
        )
        res = merge_pdfs(
            [Path(f) for f in args.files],
            Path(args.output),
            options=opts,
        )
        print(
            f"OK: {res.labels_placed} etykiet -> {res.output_pages} str. A4 ({res.output_path})"
        )
        return 0

    from etykietelina.gui import launch_gui

    launch_gui(initial_files=args.files)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
