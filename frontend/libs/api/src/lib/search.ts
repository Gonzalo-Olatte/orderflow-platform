/** Un número de orden completo, con guiones o sin ellos. */
const ORDER_NUMBER = /^([\da-f]{8})-?([\da-f]{4})-?([\da-f]{4})-?([\da-f]{4})-?([\da-f]{12})$/;

/** El número de orden escrito en el texto, en minúsculas y con guiones, o `null` si no es uno completo. */
export function orderNumber(text: string): string | null {
  return ORDER_NUMBER.exec(text.trim().toLowerCase())?.slice(1).join('-') ?? null;
}

/** Si el texto tiene cada palabra buscada, sin distinguir mayúsculas ni tildes. */
export function hasWords(text: string, query: string): boolean {
  const searched = plain(text);
  return plain(query)
    .split(/\s+/)
    .every((word) => searched.includes(word));
}

function plain(text: string): string {
  return text
    .normalize('NFD')
    .replace(/\p{Diacritic}/gu, '')
    .toLowerCase()
    .trim();
}
