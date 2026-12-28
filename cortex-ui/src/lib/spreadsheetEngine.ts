// Zero-dependency Excel-parity formula engine & grid helpers (NO eval / new Function)

export interface CellCoord {
  row: number; // 0-based
  col: number; // 0-based
}

export interface RangeStats {
  count: number;
  nonEmpty: number;
  numericCount: number;
  sum: number;
  avg: number;
  min: number;
  max: number;
}

export function colIndexToLetter(index: number): string {
  let n = index;
  let s = "";
  while (n >= 0) {
    s = String.fromCharCode((n % 26) + 65) + s;
    n = Math.floor(n / 26) - 1;
  }
  return s;
}

export function letterToColIndex(letters: string): number {
  const up = letters.toUpperCase();
  let res = 0;
  for (let i = 0; i < up.length; i++) {
    const code = up.charCodeAt(i);
    if (code < 65 || code > 90) return -1;
    res = res * 26 + (code - 64);
  }
  return res - 1;
}

export function formatCellRef(rowIdx: number, colIdx: number): string {
  return `${colIndexToLetter(colIdx)}${rowIdx + 1}`;
}

export function formatRangeRef(r1: number, c1: number, r2: number, c2: number): string {
  const minR = Math.min(r1, r2);
  const maxR = Math.max(r1, r2);
  const minC = Math.min(c1, c2);
  const maxC = Math.max(c1, c2);
  if (minR === maxR && minC === maxC) {
    return formatCellRef(minR, minC);
  }
  return `${formatCellRef(minR, minC)}:${formatCellRef(maxR, maxC)}`;
}

export function parseCellRef(ref: string): CellCoord | null {
  const m = /^([A-Za-z]+)(\d+)$/.exec(ref.trim());
  if (!m) return null;
  const col = letterToColIndex(m[1]);
  const row = parseInt(m[2], 10) - 1;
  if (col < 0 || row < 0 || Number.isNaN(row)) return null;
  return { row, col };
}

export function expandRange(startRef: string, endRef: string): CellCoord[] {
  const a = parseCellRef(startRef);
  const b = parseCellRef(endRef);
  if (!a || !b) return [];
  const minR = Math.min(a.row, b.row);
  const maxR = Math.max(a.row, b.row);
  const minC = Math.min(a.col, b.col);
  const maxC = Math.max(a.col, b.col);
  const coords: CellCoord[] = [];
  const cap = 5000;
  for (let r = minR; r <= maxR; r++) {
    for (let c = minC; c <= maxC; c++) {
      coords.push({ row: r, col: c });
      if (coords.length >= cap) return coords;
    }
  }
  return coords;
}

export function computeRangeStats(values: unknown[]): RangeStats {
  let nonEmpty = 0;
  let numericCount = 0;
  let sum = 0;
  let min = Infinity;
  let max = -Infinity;
  for (const v of values) {
    if (v === null || v === undefined || String(v).trim() === "" || v === "—") {
      continue;
    }
    nonEmpty += 1;
    const n = typeof v === "number" ? v : Number(String(v).replace(/,/g, ""));
    if (Number.isFinite(n)) {
      numericCount += 1;
      sum += n;
      if (n < min) min = n;
      if (n > max) max = n;
    }
  }
  return {
    count: values.length,
    nonEmpty,
    numericCount,
    sum,
    avg: numericCount > 0 ? sum / numericCount : 0,
    min: numericCount > 0 ? min : 0,
    max: numericCount > 0 ? max : 0,
  };
}

export function formatTsv(matrix: string[][]): string {
  return matrix.map((row) => row.map((cell) => cell.replace(/\t/g, " ").replace(/\r?\n/g, " ")).join("\t")).join("\n");
}

export function parseTsv(text: string): string[][] {
  return text
    .replace(/\r\n/g, "\n")
    .replace(/\r/g, "\n")
    .split("\n")
    .filter((line, idx, arr) => !(idx === arr.length - 1 && line === ""))
    .map((line) => line.split("\t"));
}

export function parseCsvOrTsv(text: string): string[][] {
  const cleaned = text.replace(/\r\n/g, "\n").replace(/\r/g, "\n").trim();
  if (!cleaned) return [];
  const firstLine = cleaned.split("\n")[0] || "";
  const delim = firstLine.includes("\t") ? "\t" : ",";
  const rows: string[][] = [];
  let row: string[] = [];
  let field = "";
  let inQuotes = false;
  for (let i = 0; i < cleaned.length; i++) {
    const ch = cleaned[i];
    if (inQuotes) {
      if (ch === '"') {
        if (cleaned[i + 1] === '"') {
          field += '"';
          i += 1;
        } else {
          inQuotes = false;
        }
      } else {
        field += ch;
      }
    } else if (ch === '"') {
      inQuotes = true;
    } else if (ch === delim) {
      row.push(field.trim());
      field = "";
    } else if (ch === "\n") {
      row.push(field.trim());
      rows.push(row);
      row = [];
      field = "";
    } else {
      field += ch;
    }
  }
  row.push(field.trim());
  rows.push(row);
  return rows.filter((r) => r.some((c) => c !== ""));
}

// --- Safe Recursive-Descent Formula Parser ---

type TokType =
  | "NUMBER"
  | "STRING"
  | "IDENT"
  | "OP"
  | "COLON"
  | "COMMA"
  | "LPAREN"
  | "RPAREN"
  | "EOF";

interface Token {
  type: TokType;
  value: string;
}

class FormulaError extends Error {
  code: string;
  constructor(code: string) {
    super(code);
    this.code = code;
  }
}

function tokenize(src: string): Token[] {
  const tokens: Token[] = [];
  let i = 0;
  while (i < src.length) {
    const ch = src[i];
    if (/\s/.test(ch)) {
      i += 1;
      continue;
    }
    if (ch === '"') {
      let s = "";
      i += 1;
      while (i < src.length && src[i] !== '"') {
        if (src[i] === "\\" && i + 1 < src.length) {
          s += src[i + 1];
          i += 2;
        } else {
          s += src[i];
          i += 1;
        }
      }
      if (i >= src.length) throw new FormulaError("#ERR!");
      i += 1; // closing quote
      tokens.push({ type: "STRING", value: s });
      continue;
    }
    if (/[0-9.]/.test(ch)) {
      let num = "";
      while (i < src.length && /[0-9.]/.test(src[i])) {
        num += src[i];
        i += 1;
      }
      if (!/^\d*\.?\d+$/.test(num)) throw new FormulaError("#ERR!");
      tokens.push({ type: "NUMBER", value: num });
      continue;
    }
    if (/[A-Za-z_]/.test(ch)) {
      let id = "";
      while (i < src.length && /[A-Za-z0-9_]/.test(src[i])) {
        id += src[i];
        i += 1;
      }
      tokens.push({ type: "IDENT", value: id });
      continue;
    }
    const two = src.slice(i, i + 2);
    if (["<=", ">=", "<>", "!="].includes(two)) {
      tokens.push({ type: "OP", value: two });
      i += 2;
      continue;
    }
    if (["+", "-", "*", "/", "^", "&", "=", "<", ">"].includes(ch)) {
      tokens.push({ type: "OP", value: ch });
      i += 1;
      continue;
    }
    if (ch === ":") {
      tokens.push({ type: "COLON", value: ":" });
      i += 1;
      continue;
    }
    if (ch === ",") {
      tokens.push({ type: "COMMA", value: "," });
      i += 1;
      continue;
    }
    if (ch === "(") {
      tokens.push({ type: "LPAREN", value: "(" });
      i += 1;
      continue;
    }
    if (ch === ")") {
      tokens.push({ type: "RPAREN", value: ")" });
      i += 1;
      continue;
    }
    throw new FormulaError("#ERR!");
  }
  tokens.push({ type: "EOF", value: "" });
  return tokens;
}

type EvalVal = string | number | boolean | EvalVal[];

function toNumber(v: EvalVal): number {
  if (typeof v === "number") return v;
  if (typeof v === "boolean") return v ? 1 : 0;
  if (Array.isArray(v)) return v.length > 0 ? toNumber(v[0]) : 0;
  const s = v.trim();
  if (s === "" || s === "—") return 0;
  const n = Number(s.replace(/,/g, ""));
  if (!Number.isFinite(n)) throw new FormulaError("#VALUE!");
  return n;
}

function toStr(v: EvalVal): string {
  if (Array.isArray(v)) return v.map(toStr).join(", ");
  if (typeof v === "boolean") return v ? "TRUE" : "FALSE";
  if (typeof v === "number") return Number.isInteger(v) ? String(v) : String(Number(v.toFixed(6)));
  return v;
}

function flatten(args: EvalVal[]): EvalVal[] {
  const out: EvalVal[] = [];
  for (const a of args) {
    if (Array.isArray(a)) out.push(...flatten(a));
    else out.push(a);
  }
  return out;
}

function extractNumbers(args: EvalVal[]): number[] {
  const nums: number[] = [];
  for (const item of flatten(args)) {
    if (typeof item === "number" && Number.isFinite(item)) {
      nums.push(item);
    } else if (typeof item === "string") {
      const s = item.trim();
      if (s === "" || s === "—") continue;
      const n = Number(s.replace(/,/g, ""));
      if (Number.isFinite(n)) nums.push(n);
    }
  }
  return nums;
}

function isNonEmpty(v: EvalVal): boolean {
  if (typeof v === "number") return Number.isFinite(v);
  if (typeof v === "boolean") return true;
  if (Array.isArray(v)) return v.length > 0;
  const s = v.trim();
  return s !== "" && s !== "—";
}

export type CustomFormulaFn = (args: Array<string | number | boolean>) => string | number;

function callFunction(
  name: string,
  args: EvalVal[],
  extraFunctions?: Record<string, CustomFormulaFn>
): EvalVal {
  const fn = name.toUpperCase();
  if (extraFunctions && fn in extraFunctions) {
    const flatArgs = flatten(args).map((v) =>
      typeof v === "string" || typeof v === "number" || typeof v === "boolean" ? v : String(v)
    );
    return extraFunctions[fn](flatArgs);
  }
  switch (fn) {
    case "SUM": {
      return extractNumbers(args).reduce((acc, n) => acc + n, 0);
    }
    case "AVG":
    case "AVERAGE": {
      const nums = extractNumbers(args);
      if (nums.length === 0) return 0;
      return nums.reduce((acc, n) => acc + n, 0) / nums.length;
    }
    case "COUNT": {
      return extractNumbers(args).length;
    }
    case "COUNTA": {
      return flatten(args).filter(isNonEmpty).length;
    }
    case "MIN": {
      const nums = extractNumbers(args);
      return nums.length > 0 ? Math.min(...nums) : 0;
    }
    case "MAX": {
      const nums = extractNumbers(args);
      return nums.length > 0 ? Math.max(...nums) : 0;
    }
    case "ROUND": {
      const n = toNumber(args[0] ?? 0);
      const digits = Math.max(0, Math.min(10, Math.floor(toNumber(args[1] ?? 0))));
      const factor = Math.pow(10, digits);
      return Math.round(n * factor) / factor;
    }
    case "ABS": {
      return Math.abs(toNumber(args[0] ?? 0));
    }
    case "LEN": {
      return toStr(args[0] ?? "").length;
    }
    case "UPPER": {
      return toStr(args[0] ?? "").toUpperCase();
    }
    case "LOWER": {
      return toStr(args[0] ?? "").toLowerCase();
    }
    case "TRIM": {
      return toStr(args[0] ?? "").trim();
    }
    case "CONCAT": {
      return flatten(args).map(toStr).join("");
    }
    case "IF": {
      const cond = args[0];
      const truthy =
        typeof cond === "boolean"
          ? cond
          : typeof cond === "number"
            ? cond !== 0
            : String(cond ?? "").trim() !== "" && String(cond).toUpperCase() !== "FALSE";
      return truthy ? (args[1] ?? "") : (args[2] ?? "");
    }
    default:
      throw new FormulaError("#NAME?");
  }
}

export function evaluateFormula(
  expr: string,
  getCellValue: (row: number, col: number) => unknown,
  depth = 0,
  extraFunctions?: Record<string, CustomFormulaFn>
): string | number {
  if (!expr.startsWith("=")) return expr;
  if (depth > 16) return "#REF!";
  const body = expr.slice(1).trim();
  if (!body) return "";

  try {
    const tokens = tokenize(body);
    let pos = 0;
    const peek = () => tokens[pos] || { type: "EOF", value: "" };
    const consume = () => tokens[pos++];

    const resolveCell = (coord: CellCoord): EvalVal => {
      const raw = getCellValue(coord.row, coord.col);
      if (raw === null || raw === undefined) return "";
      if (typeof raw === "number") return raw;
      if (typeof raw === "boolean") return raw;
      const s = String(raw);
      if (s.startsWith("=")) {
        return evaluateFormula(s, getCellValue, depth + 1, extraFunctions);
      }
      const trimmed = s.trim();
      if (trimmed !== "" && /^-?\d+(\.\d+)?$/.test(trimmed)) {
        const n = Number(trimmed);
        if (Number.isFinite(n)) return n;
      }
      return s;
    };

    const parseComparison = (): EvalVal => {
      let left = parseConcat();
      while (
        peek().type === "OP" &&
        ["=", "!=", "<>", "<", ">", "<=", ">="].includes(peek().value)
      ) {
        const op = consume().value;
        const right = parseConcat();
        const ln = Number(left);
        const rn = Number(right);
        const bothNum =
          String(left).trim() !== "" &&
          String(right).trim() !== "" &&
          Number.isFinite(ln) &&
          Number.isFinite(rn);
        const lVal = bothNum ? ln : toStr(left).toLowerCase();
        const rVal = bothNum ? rn : toStr(right).toLowerCase();
        if (op === "=") left = lVal === rVal;
        else if (op === "!=" || op === "<>") left = lVal !== rVal;
        else if (op === "<") left = lVal < rVal;
        else if (op === ">") left = lVal > rVal;
        else if (op === "<=") left = lVal <= rVal;
        else if (op === ">=") left = lVal >= rVal;
      }
      return left;
    };

    const parseConcat = (): EvalVal => {
      let left = parseAddSub();
      while (peek().type === "OP" && peek().value === "&") {
        consume();
        const right = parseAddSub();
        left = toStr(left) + toStr(right);
      }
      return left;
    };

    const parseAddSub = (): EvalVal => {
      let left = parseMulDiv();
      while (peek().type === "OP" && (peek().value === "+" || peek().value === "-")) {
        const op = consume().value;
        const right = parseMulDiv();
        left = op === "+" ? toNumber(left) + toNumber(right) : toNumber(left) - toNumber(right);
      }
      return left;
    };

    const parseMulDiv = (): EvalVal => {
      let left = parsePower();
      while (peek().type === "OP" && (peek().value === "*" || peek().value === "/")) {
        const op = consume().value;
        const right = parsePower();
        if (op === "*") {
          left = toNumber(left) * toNumber(right);
        } else {
          const denom = toNumber(right);
          if (denom === 0) throw new FormulaError("#DIV/0!");
          left = toNumber(left) / denom;
        }
      }
      return left;
    };

    const parsePower = (): EvalVal => {
      let left = parseUnary();
      if (peek().type === "OP" && peek().value === "^") {
        consume();
        const right = parsePower();
        left = Math.pow(toNumber(left), toNumber(right));
      }
      return left;
    };

    const parseUnary = (): EvalVal => {
      if (peek().type === "OP" && peek().value === "-") {
        consume();
        return -toNumber(parseUnary());
      }
      if (peek().type === "OP" && peek().value === "+") {
        consume();
        return toNumber(parseUnary());
      }
      return parsePrimary();
    };

    const parsePrimary = (): EvalVal => {
      const tok = peek();
      if (tok.type === "NUMBER") {
        consume();
        return Number(tok.value);
      }
      if (tok.type === "STRING") {
        consume();
        return tok.value;
      }
      if (tok.type === "LPAREN") {
        consume();
        const val = parseComparison();
        if (peek().type !== "RPAREN") throw new FormulaError("#ERR!");
        consume();
        return val;
      }
      if (tok.type === "IDENT") {
        consume();
        const upper = tok.value.toUpperCase();
        // Function call
        if (peek().type === "LPAREN") {
          consume();
          const args: EvalVal[] = [];
          if (peek().type !== "RPAREN") {
            while (true) {
              args.push(parseComparison());
              if (peek().type === "COMMA") {
                consume();
                continue;
              }
              break;
            }
          }
          if (peek().type !== "RPAREN") throw new FormulaError("#ERR!");
          consume();
          return callFunction(tok.value, args, extraFunctions);
        }
        if (upper === "TRUE") return true;
        if (upper === "FALSE") return false;
        // Range reference A1:B5
        if (peek().type === "COLON") {
          consume();
          const endTok = consume();
          if (endTok.type !== "IDENT") throw new FormulaError("#REF!");
          const coords = expandRange(tok.value, endTok.value);
          if (coords.length === 0) throw new FormulaError("#REF!");
          return coords.map(resolveCell);
        }
        // Single cell reference A1
        const coord = parseCellRef(tok.value);
        if (!coord) throw new FormulaError("#NAME?");
        return resolveCell(coord);
      }
      throw new FormulaError("#ERR!");
    };

    const result = parseComparison();
    if (peek().type !== "EOF") throw new FormulaError("#ERR!");
    if (Array.isArray(result)) return result.map(toStr).join(", ");
    if (typeof result === "boolean") return result ? "TRUE" : "FALSE";
    if (typeof result === "number") {
      if (!Number.isFinite(result)) return "#NUM!";
      return Number.isInteger(result) ? result : Number(result.toFixed(6));
    }
    return result;
  } catch (err) {
    if (err instanceof FormulaError) return err.code;
    return "#ERR!";
  }
}
