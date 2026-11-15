import { fmt } from "./fmt";

export class Cart {
  items: number[] = [];
  add(price: number): number {
    this.items.push(price);
    return this.total();
  }
  total(): number {
    return this.items.reduce((a, b) => a + b, 0);
  }
}

export function emptyHook(): void {}

export const label = (n: number) => fmt(n);
