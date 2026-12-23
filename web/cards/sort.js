// Currency amounts may use either grouping convention, e.g. €1,250 or 1.250 €.
function quantity(text) {
  const match = text.match(/^([+−-]?)\s*([\p{Sc}\p{L}]*)\s*([+−-]?)\s*(\d[\d.,\s]*)([^\d]*)$/u);
  if (!match || (match[1] && match[3])) return null;
  let digits = match[4].trim().replace(/\s/g, ' ');
  let unit = match[2] + match[5].trim();
  const currency = /\p{Sc}|^[A-Z]{3}$/u.test(unit);
  if (/^\d{1,3}(?:[, ]\d{3})+(?:\.\d+)?$/.test(digits)) digits = digits.replace(/[, ]/g, '');
  else if (/^\d{1,3}(?:[. ]\d{3})+,\d+$/.test(digits)) digits = digits.replace(/[. ]/g, '').replace(',', '.');
  else if (currency && /^[1-9]\d{0,2}(?:\.\d{3})+$/.test(digits)) digits = digits.replace(/\./g, '');
  else if (/^\d+,\d+$/.test(digits)) digits = digits.replace(',', '.');
  if (!/^\d+(?:\.\d+)?$/.test(digits)) return null;
  let n = Number(digits) * (/[−-]/.test(match[1] + match[3]) ? -1 : 1);
  if (currency && /^[kKMB]$/.test(match[5].trim())) {
    n *= { K: 1e3, M: 1e6, B: 1e9 }[match[5].trim().toUpperCase()];
    unit = match[2];
  }
  return Number.isFinite(n) ? { n, unit } : null;
}

// Mixed units have no meaningful order. Keep missing or unpriced entries
// below comparable amounts in both directions.
export function columnSort(rows, col) {
  const keys = new Map();
  let unit, unclear = false;
  for (const row of rows) {
    const value = quantity(row[col]);
    if (!value) {
      // A compound duration or qualified fare isn't a missing value.
      unclear ||= /\d/.test(row[col]);
      continue;
    }
    if (unit !== undefined && value.unit !== unit) return null;
    unit = value.unit;
    keys.set(row, value.n);
  }
  if (keys.size && unclear) return null;
  if (keys.size) return (a, b, dir) => {
    if (!keys.has(a) || !keys.has(b)) return Number(keys.has(b)) - Number(keys.has(a));
    return dir * (keys.get(a) - keys.get(b));
  };
  const collator = new Intl.Collator(undefined, { numeric: true, sensitivity: 'base' });
  return (a, b, dir) => dir * collator.compare(a[col], b[col]);
}
