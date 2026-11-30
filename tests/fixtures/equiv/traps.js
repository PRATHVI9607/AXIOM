const cp = require("child_process");
const { readFile } = require("fs");
const x = require("express");
const re = /eval\(/g; // eval(foo)
function a(req, res) {
  const t = `SELECT * FROM u WHERE id = ${req.query.id}`;
  eval(req.body.code);
  cp.exec("ls " + req.query.d);
  res.send("<b>" + req.query.n + "</b>");
  res.redirect(req.query.to);
  fetch(req.query.url);
  db.users.find({ name: req.body.name });
  el.innerHTML = req.body.h;
}
class K extends x.Router {
  m(p) { return readFile(p, () => {}); /* exec(zz) */ }
  static s = () => new Function("return 1");
}
const arrow = async (q) => { return q.token = "abcdefghijk123"; };
export default function dflt() { return crypto.createHash("md5"); }
