"""Small, dependency-free statistics used by detectors and experiments."""

import math


def binom_sf(k: int, n: int, p: float) -> float:
    """P(X >= k) for X ~ Binomial(n, p), exact (log-space sum)."""
    if k <= 0:
        return 1.0
    if k > n:
        return 0.0
    if p <= 0:
        return 0.0
    if p >= 1:
        return 1.0
    lp, lq = math.log(p), math.log1p(-p)
    terms = [math.lgamma(n + 1) - math.lgamma(i + 1) - math.lgamma(n - i + 1) + i * lp + (n - i) * lq
             for i in range(k, n + 1)]
    m = max(terms)
    return min(1.0, math.exp(m) * sum(math.exp(t - m) for t in terms))


def bh_qvalues(pvals):
    """Benjamini-Hochberg adjusted p-values (q-values), same order as input."""
    m = len(pvals)
    order = sorted(range(m), key=lambda i: pvals[i])
    q = [0.0] * m
    running = 1.0
    for rank in range(m, 0, -1):
        i = order[rank - 1]
        running = min(running, pvals[i] * m / rank)
        q[i] = min(1.0, running)
    return q


def wilson(k: int, n: int, z: float = 1.96):
    """Wilson score interval for a proportion."""
    if n == 0:
        return (float("nan"), float("nan"))
    p = k / n
    d = 1 + z * z / n
    c = (p + z * z / (2 * n)) / d
    h = z * math.sqrt(p * (1 - p) / n + z * z / (4 * n * n)) / d
    return (c - h, c + h)


def z_quantile(p: float) -> float:
    """Standard normal quantile."""
    from statistics import NormalDist
    return NormalDist().inv_cdf(p)


def norm_sf2(z: float) -> float:
    """Two-sided p-value for a standard normal statistic."""
    from statistics import NormalDist
    return 2 * (1 - NormalDist().cdf(abs(z)))


def n_per_arm_binary(p0: float, mde: float, alpha: float = 0.05, power: float = 0.8) -> int:
    """Units per arm to detect an absolute change `mde` from baseline proportion p0 (two-sided)."""
    p1 = min(max(p0 + mde, 0.0), 1.0)
    if p1 == p0:
        p1 = min(max(p0 - mde, 0.0), 1.0)
    d = abs(p1 - p0)
    if d == 0:
        return 0
    za, zb = z_quantile(1 - alpha / 2), z_quantile(power)
    pbar = (p0 + p1) / 2
    num = (za * math.sqrt(2 * pbar * (1 - pbar)) + zb * math.sqrt(p0 * (1 - p0) + p1 * (1 - p1))) ** 2
    return math.ceil(num / d ** 2)


def n_per_arm_mean(sd: float, mde: float, alpha: float = 0.05, power: float = 0.8) -> int:
    """Units per arm to detect a difference `mde` in means with common standard deviation sd."""
    if mde <= 0:
        return 0
    za, zb = z_quantile(1 - alpha / 2), z_quantile(power)
    return math.ceil(2 * ((za + zb) * sd / mde) ** 2)


def diff_in_means(treat, control, alpha: float = 0.05) -> dict:
    """Treatment minus control: difference in means with an unpooled (Welch) standard error, a
    normal-approximation CI and two-sided p-value. For 0/1 outcomes this is the difference in
    proportions. Returns None fields when either arm has fewer than 2 units."""
    nt, nc = len(treat), len(control)
    out = {"n_treat": nt, "n_control": nc, "mean_treat": None, "mean_control": None, "lift": None,
           "rel_lift": None, "se": None, "ci_low": None, "ci_high": None, "p_value": None}
    if nt < 2 or nc < 2:
        return out
    mt, mc = sum(treat) / nt, sum(control) / nc
    vt = sum((x - mt) ** 2 for x in treat) / (nt - 1)
    vc = sum((x - mc) ** 2 for x in control) / (nc - 1)
    se = math.sqrt(vt / nt + vc / nc)
    lift = mt - mc
    z = z_quantile(1 - alpha / 2)
    out.update(mean_treat=mt, mean_control=mc, lift=lift, rel_lift=(lift / mc) if mc else None, se=se,
               ci_low=lift - z * se, ci_high=lift + z * se)
    if se > 0:
        out["p_value"] = norm_sf2(lift / se)
    else:
        out["p_value"] = 1.0 if lift == 0 else 0.0
    return out
