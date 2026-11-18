class Widget {
  constructor(el) {
    this.el = el;
    this.onDone = null;
  }
  render() {
    this.count += 1;
    this.el.textContent = String(this.count);
  }
  mount() {
    this.count = 0;
  }
}
module.exports = { Widget };
