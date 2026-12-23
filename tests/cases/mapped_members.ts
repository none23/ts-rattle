type Rec = { [K in "a" | "b"]: Rec[K] };
declare let r: Rec; r.a;
type Child<T> = { [P in keyof T]: Child<T>[P] };
declare let c: Child<{ x: number; y: string }>; const cx: string = c.x;
type Fix<T> = { [P in keyof T]: P extends "x" ? Fix<T>["y"] : T[P] };
declare let f: Fix<{ x: number; y: string }>; const fx: number = f.x;
type Loop<T> = { [P in keyof T]: P extends "x" ? Loop<T>["y"] : P extends "y" ? Loop<T>["x"] : T[P] };
declare let l: Loop<{ x: number; y: string; z: boolean }>; const lx: number = l.x; const ly: string = l.y;
type G = Loop<{ x: 1; y: 2; z: 3 }>["x"]; const g: G = "q";
type Opt<T> = { [P in keyof T]?: T[P] }; type OI = Opt<{ a: 1; b: 2 }>["a"]; const oi: OI = 5;
type Req<T> = { [P in keyof T]-?: T[P] }; type RI = Req<{ a?: 1; b?: 2 }>["a"]; const ri: RI = undefined;
interface Box<T> { v: T; w?: T; m(): T } type BI = Box<string>["w"]; const bi: BI = 3; type BM = Opt<Box<number>>["m"]; const bm: BM = 4;
type Rename<T> = { [P in keyof T as `get${Capitalize<P & string>}`]: () => T[P] }; const rn: Rename<{ a: 1 }>["getA"] = 3;
type Self<T extends { [K in keyof T]: Self<T>[K] }> = T; const s: Self<{ a: 1 }> = { a: 2 };
function gen<T extends { a: string }>(t: Opt<T>, k: keyof T) { const v: T["a"] = t.a; const w: Opt<T>["a"] = 3; return v; }
type E1 = Record<"p" | "q", number>["p"]; const e1: E1 = "z"; type E2 = Partial<Record<string, 1>>["zz"]; const e2: E2 = "z";
