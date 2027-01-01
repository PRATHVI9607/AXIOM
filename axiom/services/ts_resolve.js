// Resolves every call of the queried files to its declaration with the TypeScript compiler API.
// stdin: {typescript, root, files, query}; stdout: {file: {calls: [[line, name, file, first, last]], imports}}.
'use strict';
const fs = require('fs');
const path = require('path');

const input = JSON.parse(fs.readFileSync(0, 'utf8'));
const ts = require(input.typescript);

function options() {
  let found = {};
  for (const name of ['tsconfig.json', 'jsconfig.json']) {
    const file = path.join(input.root, name);
    if (!fs.existsSync(file)) continue;
    const json = ts.readConfigFile(file, ts.sys.readFile).config || {};
    found = ts.parseJsonConfigFileContent({ ...json, files: [], include: [] }, ts.sys, input.root).options;
    break;
  }
  return {
    ...found,
    allowJs: true,
    checkJs: true,
    noEmit: true,
    skipLibCheck: true,
    maxNodeModuleJsDepth: 0,
    target: ts.ScriptTarget.ESNext,
    module: ts.ModuleKind.ESNext,
    moduleResolution: ts.ModuleResolutionKind.Bundler,
    jsx: ts.JsxEmit.Preserve,
    types: [],
  };
}

const program = ts.createProgram(input.files, options());
const checker = program.getTypeChecker();
const project = new Set(input.files);

/** The function with a body that declaration `decl` stands for, if any. */
function implementation(decl, seen = new Set()) {
  if (!decl || seen.has(decl)) return undefined;
  seen.add(decl);
  // `o.f()` on a getter runs what the getter returns, not the getter
  if (ts.isGetAccessorDeclaration(decl) || ts.isSetAccessorDeclaration(decl)) return undefined;
  // a `let` or `var` may hold another function by the time it is called
  if (ts.isVariableDeclaration(decl) && !(ts.getCombinedNodeFlags(decl) & ts.NodeFlags.Const)) {
    return undefined;
  }
  if (ts.isFunctionLike(decl)) {
    if (decl.body) return decl;
    // an overload or interface signature: the implementation shares its symbol
    const symbol = decl.symbol;
    return symbol && (symbol.declarations || []).find((d) => ts.isFunctionLike(d) && d.body);
  }
  if (ts.isClassLike(decl)) {
    const ctor = decl.members.find((m) => ts.isConstructorDeclaration(m) && m.body);
    return ctor;
  }
  if (ts.isBinaryExpression(decl)) return implementation(decl.right, seen);
  if (ts.isPropertyAccessExpression(decl) && ts.isBinaryExpression(decl.parent)) {
    return implementation(decl.parent.right, seen);
  }
  if (ts.isVariableDeclaration(decl) || ts.isPropertyAssignment(decl) || ts.isPropertyDeclaration(decl)) {
    return decl.initializer && implementation(decl.initializer, seen);
  }
  if (ts.isShorthandPropertyAssignment(decl)) {
    return fromSymbol(checker.getShorthandAssignmentValueSymbol(decl), seen);
  }
  if (ts.isExportAssignment(decl)) return implementation(decl.expression, seen);
  if (ts.isIdentifier(decl) || ts.isPropertyAccessExpression(decl)) {
    return fromSymbol(checker.getSymbolAtLocation(decl), seen);
  }
  return undefined;
}

function fromSymbol(symbol, seen) {
  if (!symbol) return undefined;
  if (symbol.flags & ts.SymbolFlags.Alias) symbol = checker.getAliasedSymbol(symbol);
  for (const decl of symbol.declarations || []) {
    const found = implementation(decl, seen);
    if (found) return found;
  }
  return undefined;
}

function target(call) {
  const signature = checker.getResolvedSignature(call);
  const callee = call.expression || call.tag;
  const name = ts.isPropertyAccessExpression(callee) ? callee.name : callee;
  // an interface method or a function type has no body: follow the value that was written
  return (
    (signature && implementation(signature.declaration)) ||
    fromSymbol(checker.getSymbolAtLocation(name), new Set())
  );
}

const line = (source, pos) => source.getLineAndCharacterOfPosition(pos).line + 1;
const out = {};
for (const file of input.query) {
  const source = program.getSourceFile(file);
  if (!source) continue;
  const calls = [];
  const imports = new Set();
  const visit = (node) => {
    if (ts.isCallExpression(node) || ts.isNewExpression(node) || ts.isTaggedTemplateExpression(node)) {
      const found = target(node);
      const into = found && found.getSourceFile().fileName;
      if (found && project.has(into)) {
        const callee = node.expression || node.tag;
        const at = ts.isPropertyAccessExpression(callee) ? callee.name : callee;
        const own = found.getSourceFile();
        calls.push([
          line(source, at.getEnd()),
          ts.isIdentifier(at) || ts.isPrivateIdentifier(at) ? at.text : '',
          into,
          line(own, found.getStart(own)),
          line(own, found.getEnd()),
        ]);
      }
    }
    ts.forEachChild(node, visit);
  };
  visit(source);
  for (const { fileName: text } of ts.preProcessFile(source.text, true, true).importedFiles) {
    const resolved = ts.resolveModuleName(text, file, program.getCompilerOptions(), ts.sys).resolvedModule;
    if (resolved && project.has(resolved.resolvedFileName)) imports.add(resolved.resolvedFileName);
  }
  out[file] = { calls, imports: [...imports] };
}
process.stdout.write(JSON.stringify(out));
