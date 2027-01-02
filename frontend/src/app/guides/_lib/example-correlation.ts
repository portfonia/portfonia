// Pure correlation-groups example for /guides/jade-correlation and JadeDemo (issue #863).
import { CORRELATION_CLOSES } from "../_data/correlation-closes";

export const CORRELATION_DAYS = 120;
export const CORRELATION_THRESHOLD = 0.8;

export type CorrelationHoldingSpec = {
  symbol: string;
  name: string;
  share: number;
};

export const CORRELATION_HOLDINGS: readonly CorrelationHoldingSpec[] = [
  { symbol: "SPY", name: "SPDR S&P 500 ETF Trust", share: 0.25 },
  { symbol: "QQQ", name: "Invesco QQQ Trust", share: 0.15 },
  { symbol: "IWF", name: "iShares Russell 1000 Growth ETF", share: 0.1 },
  { symbol: "IWD", name: "iShares Russell 1000 Value ETF", share: 0.15 },
  { symbol: "AGG", name: "iShares Core U.S. Aggregate Bond ETF", share: 0.2 },
  { symbol: "TLT", name: "iShares 20+ Year Treasury Bond ETF", share: 0.05 },
  { symbol: "GLD", name: "SPDR Gold Shares", share: 0.1 },
];

export type CorrelationExampleGroup = {
  share: number;
  members: CorrelationHoldingSpec[];
};

export type CorrelationExample = {
  start: string;
  end: string;
  days: number;
  threshold: number;
  holdings: readonly CorrelationHoldingSpec[];
  matrix: number[][];
  groups: CorrelationExampleGroup[];
  alone: CorrelationHoldingSpec[];
  pairHigh: [string, string];
  high: number;
  pairLow: [string, string];
  low: number;
  nearMiss: number;
};

function pearson(a: readonly number[], b: readonly number[]): number {
  const n = a.length;
  let meanA = 0;
  let meanB = 0;
  for (let i = 0; i < n; i++) {
    meanA += a[i];
    meanB += b[i];
  }
  meanA /= n;
  meanB /= n;
  let num = 0;
  let denA = 0;
  let denB = 0;
  for (let i = 0; i < n; i++) {
    const da = a[i] - meanA;
    const db = b[i] - meanB;
    num += da * db;
    denA += da * da;
    denB += db * db;
  }
  return num / Math.sqrt(denA * denB);
}

export function clusterCorrelations(matrix: readonly (readonly number[])[], threshold = CORRELATION_THRESHOLD): number[][] {
  const groups: number[][] = matrix.map((_, i) => [i]);
  while (groups.length > 1) {
    let bestA = -1;
    let bestB = -1;
    let bestMin = threshold;
    for (let a = 0; a < groups.length; a++) {
      for (let b = a + 1; b < groups.length; b++) {
        let lowest = Infinity;
        for (const i of groups[a]) {
          for (const j of groups[b]) {
            if (matrix[i][j] < lowest) lowest = matrix[i][j];
          }
        }
        if (lowest > bestMin) {
          bestMin = lowest;
          bestA = a;
          bestB = b;
        }
      }
    }
    if (bestA < 0) break;
    groups[bestA] = [...groups[bestA], ...groups[bestB]];
    groups.splice(bestB, 1);
  }
  return groups.filter((g) => g.length >= 2);
}

export function correlationExample(): CorrelationExample {
  const k = CORRELATION_HOLDINGS.length;
  const returns: number[][] = Array.from({ length: k }, () => []);
  for (let row = 1; row < CORRELATION_CLOSES.length; row++) {
    for (let j = 0; j < k; j++) {
      const prev = CORRELATION_CLOSES[row - 1][j + 1] as number;
      const cur = CORRELATION_CLOSES[row][j + 1] as number;
      returns[j].push(cur / prev - 1);
    }
  }
  const matrix: number[][] = Array.from({ length: k }, (_, i) =>
    Array.from({ length: k }, (__, j) => (i === j ? 1 : pearson(returns[i], returns[j]))),
  );
  const clusters = clusterCorrelations(matrix, CORRELATION_THRESHOLD);
  const groupedIndices = new Set<number>();
  const groups: CorrelationExampleGroup[] = clusters
    .map((cluster) => {
      for (const idx of cluster) groupedIndices.add(idx);
      const sorted = [...cluster].sort((a, b) => CORRELATION_HOLDINGS[b].share - CORRELATION_HOLDINGS[a].share || a - b);
      const share = sorted.reduce((acc, idx) => acc + CORRELATION_HOLDINGS[idx].share, 0);
      return {
        share,
        firstIndex: Math.min(...sorted),
        members: sorted.map((idx) => CORRELATION_HOLDINGS[idx]),
      };
    })
    .sort((a, b) => b.share - a.share || a.firstIndex - b.firstIndex)
    .map(({ share, members }) => ({ share, members }));

  const alone = CORRELATION_HOLDINGS.filter((_, idx) => !groupedIndices.has(idx));

  let high = -Infinity;
  let pairHigh: [string, string] = [CORRELATION_HOLDINGS[0].symbol, CORRELATION_HOLDINGS[1].symbol];
  let low = Infinity;
  let pairLow: [string, string] = [CORRELATION_HOLDINGS[0].symbol, CORRELATION_HOLDINGS[1].symbol];
  for (let i = 0; i < k; i++) {
    for (let j = i + 1; j < k; j++) {
      const val = matrix[i][j];
      if (val > high) {
        high = val;
        pairHigh = [CORRELATION_HOLDINGS[i].symbol, CORRELATION_HOLDINGS[j].symbol];
      }
      if (val < low) {
        low = val;
        pairLow = [CORRELATION_HOLDINGS[i].symbol, CORRELATION_HOLDINGS[j].symbol];
      }
    }
  }
  const spyIdx = CORRELATION_HOLDINGS.findIndex((h) => h.symbol === "SPY");
  const iwdIdx = CORRELATION_HOLDINGS.findIndex((h) => h.symbol === "IWD");

  return {
    start: CORRELATION_CLOSES[0][0],
    end: CORRELATION_CLOSES[CORRELATION_CLOSES.length - 1][0],
    days: CORRELATION_DAYS,
    threshold: CORRELATION_THRESHOLD,
    holdings: CORRELATION_HOLDINGS,
    matrix,
    groups,
    alone,
    pairHigh,
    high,
    pairLow,
    low,
    nearMiss: matrix[iwdIdx][spyIdx],
  };
}
