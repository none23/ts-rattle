export const radix = 0x100000000000000000000000000000000000000000000000000000000000000;
export const big = 0x1fffffffffffffffffffffffffffffffffffffffffffffffffffffffffffffn;
export const enum Values {
  A = 3 ** 100,
  B = 37 ** 153,
  C = 0b11110001001000100110011100010001001100110001011000101000100010100111110000101100101000111110011111000111111111111111111111111111111111111111111111111111111
}

export enum Edges {
  NaN = 0 / 0,
  NegativeInfinity = -1 / 0,
  Overflow = 1e308 * 10,
  SignedZero = -0,
  InvalidRoot = (-1) ** 0.5,
  RemainderByZero = 5 % 0,
  Word = (-1 >>> 0),
  NegativeShift = 1 << -1,
  Rounded = (9007199254740993 - 9007199254740992),
  Underflow = 5e-324 / 2
}
