import { fetchUser as fu } from './api/users';
const lodash = require('lodash');

function plain(a) {
  return arrow(a) + fu(a);
}

const arrow = (x) => {
  return x.map((y) => helperOf(y));
};

const obj = {
  method: function (z) {
    return plain(z);
  },
};

class Widget {
  render() {
    this.update();
    return plain(1);
  }
  update() {}
  handler = () => this.render();
}

function helperOf(v) {
  if (v) {
    return v;
  } else if (v === 2) {
    return 2;
  }
  return null;
}
