export interface Label {
  text: string;
  active: boolean;
}

export function create(text: string): Label;
export function transform(input: Label, rename: (text: string) => string): Promise<Label>;
export function select(items: string[], keep: (text: string) => boolean): string[];
