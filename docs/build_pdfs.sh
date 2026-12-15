#!/bin/bash
# Renders the submission documents to PDF with headless Chrome.
set -e
cd "$(dirname "$0")"
CHROME="/Applications/Google Chrome.app/Contents/MacOS/Google Chrome"
for pair in "technical_description:دفترجي – الوصف التقني" "data_statement:دفترجي – بيان مصدر البيانات"; do
  src="${pair%%:*}"; out="${pair#*:}.pdf"
  "$CHROME" --headless=new --disable-gpu --no-pdf-header-footer --run-all-compositor-stages-before-draw \
    --virtual-time-budget=5000 --print-to-pdf="$out" "file://$PWD/$src.html" 2>/dev/null
  echo "Wrote: docs/$out"
done
