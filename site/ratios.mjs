// Use the decimal representation of the published inputs. Binary floating-point
// rounding can move an exact boundary by a hundredth in either direction.
function decimal(value) {
  const [mantissa, exponent = "0"] = String(value).toLowerCase().split("e");
  const [whole, fraction = ""] = mantissa.split(".");
  const scale = fraction.length - Number(exponent);
  const digits = BigInt(whole + fraction);
  return scale < 0 ? [digits * 10n ** BigInt(-scale), 1n] : [digits, 10n ** BigInt(scale)];
}

function divide(numerator, denominator, rounding) {
  if (numerator == null || denominator == null || Number(denominator) <= 0) return null;
  const [n, nScale] = decimal(numerator);
  const [d, dScale] = decimal(denominator);
  const top = 100n * n * dScale;
  const bottom = d * nScale;
  const remainder = top % bottom;
  const increment = rounding === "up" ? remainder > 0n : rounding === "nearest" && remainder * 2n >= bottom;
  const cents = top / bottom + BigInt(increment);
  return `${cents / 100n}.${String(cents % 100n).padStart(2, "0")}`;
}

export function capacityRatio(candidate, reference) {
  return {
    lower: divide(candidate.lower, reference.upper, "down"),
    upper: divide(candidate.upper, reference.lower, "up"),
  };
}

export function latencyRatio(candidate, reference) {
  return {
    median: divide(candidate.median, reference.median, "nearest"),
    lower: divide(candidate.min, reference.max, "down"),
    upper: divide(candidate.max, reference.min, "up"),
  };
}

// v1 uses the smaller positive median as the denominator, with a strict 5% cut.
export function tied(candidate, reference) {
  if (candidate == null || reference == null) return false;
  const [a, aScale] = decimal(candidate);
  const [b, bScale] = decimal(reference);
  const left = a * bScale;
  const right = b * aScale;
  if (left === right) return true;
  const [low, high] = left < right ? [left, right] : [right, left];
  return low > 0n && (high - low) * 20n < low;
}
