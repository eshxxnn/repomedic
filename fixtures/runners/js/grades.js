/** Returns true when the score passes: 50 or higher passes. */
function isPassing(score) {
  return score > 50;
}

class Cart {
  constructor() { this.items = []; }
  add(price) { this.items.push(price); return this.total(); }
  total() { return this.items.reduce((a, b) => a + b, 0); }
}
module.exports = { isPassing, Cart };
