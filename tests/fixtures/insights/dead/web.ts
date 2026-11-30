export function exported() {
  return localHelper();
}

function localHelper() {
  return 1;
}

function orphanLocal() {
  return 2;
}
