const quantity = value => {
  if (typeof value === 'number') return value;
  const text = String(value ?? '').trim().replace(/\s/g, '').replace(',', '.');
  return text ? Number(text) : 0;
};

export function compareDocumentLines(plLines, invoiceLines) {
  const grouped = new Map();
  for (const [side, lines] of [['pl', plLines], ['invoice', invoiceLines]]) {
    lines.forEach((line, index) => {
      const sku = String(line.sku || '').trim().toUpperCase();
      const key = sku || `${side}-sin-sku-${index}`;
      if (!grouped.has(key)) grouped.set(key, {
        key, sku: sku || 'Sin SKU', description: line.description_es || line.description_en || '',
        pl: { quantity: 0, boxes: 0, rows: [], firstIndex: null },
        invoice: { quantity: 0, boxes: 0, rows: [], firstIndex: null },
      });
      const item = grouped.get(key);
      const part = item[side];
      part.quantity += quantity(line.quantity);
      part.boxes += quantity(line.boxes);
      part.rows.push(line.source_row || '—');
      if (part.firstIndex === null) part.firstIndex = index;
    });
  }
  return [...grouped.values()].map(item => {
    const hasPl = item.pl.rows.length > 0;
    const hasInvoice = item.invoice.rows.length > 0;
    let status = 'Coincide';
    if (item.sku === 'Sin SKU') status = 'Sin SKU para cruzar';
    else if (!hasPl) status = 'Sólo en Invoice';
    else if (!hasInvoice) status = 'Sólo en PL';
    else if (Math.abs(item.pl.quantity - item.invoice.quantity) > 0.000001) status = 'Cantidad distinta';
    else if (Math.abs(item.pl.boxes - item.invoice.boxes) > 0.000001) status = 'Cajas distintas';
    return { ...item, difference: item.invoice.quantity - item.pl.quantity, status, matches: status === 'Coincide' };
  }).sort((a, b) => Number(a.matches) - Number(b.matches) || a.sku.localeCompare(b.sku));
}
