export class Repo<T> {
  find(id: number): T | null {
    return this.load(id);
  }
  private load(id: number): T | null {
    return null;
  }
}

export function build(): Repo<string> {
  return new Repo<string>();
}
