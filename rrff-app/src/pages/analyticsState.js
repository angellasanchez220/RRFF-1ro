export function buildGlobalFilters(globalState) {
  return Object.fromEntries(Object.entries(globalState).filter(([,value])=>value).map(([key,value])=>[
    key, ['familia','formato','tienda'].includes(key) ? [value] : value,
  ]));
}

export function updateCardConfig(config, key, value) {
  return { ...config, [key]: value };
}
