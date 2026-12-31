export function create(text) {
  return {text, active: text.trim().length > 0};
}

export async function transform(input, rename) {
  await Promise.resolve();
  input.text = rename(input.text);
  return input;
}

export function select(items, keep) {
  return items.filter(keep);
}
