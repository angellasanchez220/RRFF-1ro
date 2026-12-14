export function prepareTableRows(rows, { search = '', sortKey, direction = 1, page = 0, pageSize = 10 } = {}) {
  const needle = String(search).trim().toLocaleLowerCase('es');
  const filtered = needle
    ? rows.filter(row => Object.values(row).some(value => String(value ?? '').toLocaleLowerCase('es').includes(needle)))
    : rows;
  const ordered = sortKey ? [...filtered].sort((a, b) => String(a[sortKey] ?? '').localeCompare(
    String(b[sortKey] ?? ''), 'es', { numeric: true, sensitivity: 'base' }) * direction) : filtered;
  const pages = Math.max(1, Math.ceil(ordered.length / pageSize));
  const safePage = Math.max(0, Math.min(page, pages - 1));
  return {
    totalCount: rows.length,
    filteredCount: filtered.length,
    pages,
    safePage,
    visible: ordered.slice(safePage * pageSize, (safePage + 1) * pageSize),
  };
}
