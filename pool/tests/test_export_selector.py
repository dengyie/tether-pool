"""
tests/test_export_selector.py - pure composition policy for /v1/export/clash.

No DB, no FastAPI: `select_nodes` is a pure function of (nodes, config, prev
membership), which is what makes the churn/diversity rules testable in isolation
(see core/export_selector.py for the policy rationale, §108).
"""

import itertools

from core.export_selector import (
    EU_REGION_CODES,
    SHARE_ALLOW_TAG,
    SHARE_DENY_TAG,
    SelectionConfig,
    effective_latency,
    export_score,
    floor_bucket_of,
    is_misc_region,
    is_node_export_shareable,
    select_nodes,
    source_bucket_of,
)
from core.models import HealthStatus, ProxyNode

_HOST_SEQ = itertools.count(1)
_AUTO = object()


def _n(
    name,
    latency=500,
    exit_ip=_AUTO,
    region="us-west",
    status=HealthStatus.HEALTHY.value,
    fault_domain="",
    egress_type="native_ipv4",
    host=None,
    port=None,
    consecutive_failures=0,
    latency_ewma=None,
    tags=None,
):
    i = next(_HOST_SEQ)
    if exit_ip is _AUTO:
        exit_ip = f"198.51.100.{i % 250 + 1}"
    return ProxyNode(
        name=name,
        host=host or f"10.20.0.{i}",
        port=port or 10000 + i,
        region=region,
        egress_type=egress_type,
        tags=list(tags or []),
        status=status,
        latency_ms=latency,
        latency_ewma=latency_ewma,
        exit_ip=exit_ip,
        fault_domain=fault_domain,
        consecutive_failures=consecutive_failures,
    )


def _names(selection):
    return [n.name for n in selection.nodes]


def test_quality_order_score_then_latency_then_name():
    # 500/600 ms sit in the same 83 band: latency is the secondary key.
    slow = _n("aaa", latency=600)
    fast = _n("zzz", latency=500)
    sel = select_nodes([slow, fast], SelectionConfig(limit=2))
    assert _names(sel) == ["zzz", "aaa"]

    # Same score and same latency: name is the deterministic tie-break.
    b = _n("b", latency=500)
    a = _n("a", latency=500)
    sel = select_nodes([b, a], SelectionConfig(limit=2))
    assert _names(sel) == ["a", "b"]


def test_endpoint_dedupe_keeps_best_representative():
    low = _n("dup-low", latency=500, host="10.30.0.1", port=1080, exit_ip="198.51.100.10")
    high = _n("dup-high", latency=200, host="10.30.0.1", port=1080, exit_ip="198.51.100.11")
    other = _n("other", latency=500, host="10.30.0.2", port=1080, exit_ip="198.51.100.12")
    sel = select_nodes([low, high, other], SelectionConfig(limit=5))
    assert _names(sel) == ["dup-high", "other"]
    assert sel.qualified == 2


def test_exit_ip_dedupe_keeps_best_and_ignores_empty():
    best = _n("best", latency=200, exit_ip="203.0.113.9")
    same_exit = _n("same-exit", latency=500, exit_ip="203.0.113.9")
    sel = select_nodes([best, same_exit], SelectionConfig(limit=5))
    assert _names(sel) == ["best"]
    assert sel.qualified == 1

    # Unknown exit IP (never probed) must not collide with other unknowns.
    # (No exit_ip costs 10 points, so these need a faster latency to pass 70.)
    u1 = _n("u1", latency=200, exit_ip="")
    u2 = _n("u2", latency=200, exit_ip="")
    sel = select_nodes([u1, u2], SelectionConfig(limit=5))
    assert _names(sel) == ["u1", "u2"]


def test_cn_region_excluded_by_default_but_configurable():
    cn = _n("cn-fast", region="cn", latency=100)
    jp = _n("jp", region="tokyo", latency=500)

    default = select_nodes([cn, jp], SelectionConfig(limit=5))
    assert _names(default) == ["jp"]
    assert default.eligible == 1

    allowed = select_nodes([cn, jp], SelectionConfig(limit=5, exclude_cn=False))
    assert _names(allowed) == ["cn-fast", "jp"]


def test_fault_domain_cap_limits_a_crowded_domain():
    crowded = [_n(f"same{i:02d}", latency=500, fault_domain="cue-us") for i in range(12)]
    spread = [_n(f"other{i:02d}", latency=500, fault_domain=f"fd{i}") for i in range(3)]

    # Capacity under cap=2: 3 distinct domains + 2 from cue-us = 5, even though
    # the limit (12) and the qualified set (15) are larger.
    sel = select_nodes(crowded + spread, SelectionConfig(limit=12, fault_domain_cap=2))
    assert len(sel.nodes) == 5
    assert sum(1 for n in sel.nodes if n.fault_domain == "cue-us") == 2
    assert sel.fd_max == 2
    assert sel.truncated is True


def test_newcomer_budget_bounds_displacement():
    incumbents = [_n(f"old{i:02d}", latency=500) for i in range(30)]
    cfg = SelectionConfig(limit=30, max_new=5)
    first = select_nodes(incumbents, cfg)
    assert len(first.nodes) == 30

    challengers = [_n(f"new{i:02d}", latency=100) for i in range(10)]
    second = select_nodes(incumbents + challengers, cfg, prev_names=first.names)
    assert len(second.nodes) == 30
    assert second.newcomers == 5
    assert sum(1 for n in second.nodes if n.name.startswith("new")) == 5
    assert _names(second)[:5] == [f"new{i:02d}" for i in range(5)]
    assert sum(1 for n in second.nodes if n.name.startswith("old")) == 25


def test_budget_is_a_cap_not_a_quota():
    """Worse challengers must not displace incumbents just because budget exists.

    Regression guard for the first draft: placing `newcomers[:max_new]` ahead of
    incumbents unconditionally swapped 5 nodes every sweep even with no real
    quality change (a quota). The budget must only gate *superior* challengers.
    """
    incumbents = [_n(f"a{i:02d}", latency=500) for i in range(30)]
    cfg = SelectionConfig(limit=30, max_new=5)
    first = select_nodes(incumbents, cfg)

    # Same score band (83) but later names -> rank below every incumbent.
    worse = [_n(f"z{i:02d}", latency=500) for i in range(10)]
    second = select_nodes(incumbents + worse, cfg, prev_names=first.names)
    assert second.newcomers == 0
    assert all(n.name.startswith("a") for n in second.nodes)


def test_budget_skipped_newcomers_fill_free_slots_without_displacing():
    """A stricter displacement cap must not ship a half-empty subscription.

    When incumbents go unhealthy the budget is exhausted by the best challengers;
    the rest may still fill the leftover slots because that displaces nobody.
    """
    incumbents = [_n(f"old{i:02d}", latency=500) for i in range(30)]
    cfg = SelectionConfig(limit=30, max_new=5)
    first = select_nodes(incumbents, cfg)

    survivors = incumbents[:20]  # 10 incumbents drop out of the eligible set
    challengers = [_n(f"new{i:02d}", latency=100) for i in range(10)]
    second = select_nodes(survivors + challengers, cfg, prev_names=first.names)

    assert len(second.nodes) == 30
    assert second.newcomers == 10          # 5 displaced + 5 filling free slots
    assert sum(1 for n in second.nodes if n.name.startswith("old")) == 20
    assert sum(1 for n in second.nodes if n.name.startswith("new")) == 10


def test_equal_score_band_jitter_must_not_rotate_the_pool():
    """Production is a wall of same-score nodes a few ms apart.

    Measured 2026-12-10: 192 eligible nodes, 187 of them in the 83 band, and the
    live slot-30/31 boundary was 445.1 ms vs 446.0 ms. Ranking breaks ties on
    latency, so probe jitter reshuffles that boundary every sweep; a rank-based
    swap rule then rotates `max_new` members per generation forever. Displacement
    must require a strictly better score band instead.
    """
    incumbents = [_n(f"cur{i:02d}", latency=440 + i) for i in range(30)]
    cfg = SelectionConfig(limit=30, max_new=5)
    first = select_nodes(incumbents, cfg)

    # Same 83 band, marginally faster probes: they outrank incumbents on latency
    # but that is noise, so membership must not move.
    jitter = [_n(f"jit{i:02d}", latency=430 + i) for i in range(10)]
    second = select_nodes(jitter + incumbents, cfg, prev_names=first.names)
    assert second.newcomers == 0
    assert all(n.name.startswith("cur") for n in second.nodes)
    assert second.membership_hash == first.membership_hash

    # A genuine tier jump (83 -> 92) still buys a slot, still capped by max_new.
    better = [_n(f"up{i:02d}", latency=100) for i in range(10)]
    third = select_nodes(better + incumbents, cfg, prev_names=first.names)
    assert third.newcomers == 5
    assert sum(1 for n in third.nodes if n.name.startswith("up")) == 5
    assert sum(1 for n in third.nodes if n.name.startswith("cur")) == 25


def test_smoothed_latency_disqualifies_a_one_lucky_probe():
    """§110: 生产实测 sub-892 末次 362ms / 中位 1198ms 仍然在导出名单里。

    A single fast sample must not buy an export slot for a node that is normally
    over a second: it scores 67 on the smoothed value and drops out under the
    §110-era threshold of 70, which is both the quality fix and the churn fix
    (it used to enter on the lucky probe and leave on the next slow one).

    Threshold pinned explicitly at 70: the §114 default is now 65, so the 67
    band is admissible again and the default would no longer express §110's
    point — the smoothing must disqualify this node *at any* threshold above 67.
    """
    lucky = _n("lucky", latency=362, latency_ewma=1198)
    steady = _n("steady", latency=362)
    sel = select_nodes([lucky, steady], SelectionConfig(limit=5, min_score=70))

    assert effective_latency(lucky) == 1198
    assert export_score(lucky) == 67
    assert export_score(steady) == 83
    assert _names(sel) == ["steady"]
    assert sel.eligible == 1


def test_smoothed_latency_absent_falls_back_to_last_sample():
    """Pre-EWMA rows (and yaml-only nodes) must keep the old behaviour."""
    raw = _n("raw", latency=362)
    assert effective_latency(raw) == 362
    assert export_score(raw) == 83


def test_smoothed_latency_is_the_ranking_tie_breaker():
    """Same score band, same raw sample: the smoothed value decides the order."""
    smooth = _n("smooth", latency=500, latency_ewma=650)
    fast = _n("fast", latency=500)
    sel = select_nodes([smooth, fast], SelectionConfig(limit=2))
    assert _names(sel) == ["fast", "smooth"]
    assert export_score(smooth) == export_score(fast) == 83


def test_zero_newcomer_budget_freezes_membership():
    incumbents = [_n(f"old{i:02d}", latency=500) for i in range(30)]
    cfg = SelectionConfig(limit=30, max_new=5)
    first = select_nodes(incumbents, cfg)

    challengers = [_n(f"new{i:02d}", latency=100) for i in range(10)]
    frozen = select_nodes(
        incumbents + challengers,
        SelectionConfig(limit=30, max_new=0),
        prev_names=first.names,
    )
    assert frozen.newcomers == 0
    assert all(n.name.startswith("old") for n in frozen.nodes)


def test_first_generation_has_no_newcomer_budget():
    """Cold start has no incumbents: the budget must not cap the first fill."""
    nodes = [_n(f"n{i:02d}", latency=500) for i in range(30)]
    sel = select_nodes(nodes, SelectionConfig(limit=30, max_new=5))
    assert len(sel.nodes) == 30
    assert sel.newcomers == 0  # no previous membership -> nothing "changed"


def test_min_score_region_and_eligible_stats():
    ok = _n("ok", latency=200, region="us-west")
    low = _n("low", latency=2000)          # 67, below an explicit min_score 70
    jp = _n("jp", region="tokyo", latency=200)

    # min_score pinned at 70 on purpose: this test is about the filter machinery
    # and the region predicate, not about which number ships as the default
    # (§114 moved the default to 65; see test_default_min_score_admits_67_band).
    sel = select_nodes([ok, low, jp], SelectionConfig(limit=30, min_score=70,
                                                      region="us-west"))
    assert _names(sel) == ["ok"]
    assert sel.eligible == 1
    assert sel.qualified == 1


def test_default_min_score_admits_67_band():
    """§114 (2026-12-10, 用户口径): 默认 min_score 65 —— 67 档 (海外节点) 可导出。

    70 fell exactly between the two latency buckets (<=700ms -> 83, 700ms~5s ->
    67), so every overseas node (RTT to tebi is necessarily >700ms) scored 67 and
    was excluded; `region=us-east` returned 0 members on production. 65 admits
    the 67 band only: the 83 band's membership and order are untouched.
    """
    ok = _n("ok", latency=500)              # <=700ms band -> 83
    overseas = _n("overseas", latency=2000)  # 67 band
    hopeless = _n("hopeless", latency=6000)  # 50, still below the default

    sel = select_nodes([ok, overseas, hopeless], SelectionConfig(limit=30))
    assert SelectionConfig.min_score == 65
    assert export_score(ok) == 83
    assert export_score(overseas) == 67
    assert export_score(hopeless) == 50
    # Quality order: 83 first, then 67; the 50 node stays out at the new default.
    assert _names(sel) == ["ok", "overseas"]
    assert sel.eligible == 2
    assert sel.qualified == 2


def test_non_servable_statuses_never_selected():
    dead = _n("dead", status=HealthStatus.DEAD.value)
    disabled = _n("disabled", status=HealthStatus.DISABLED.value)
    sel = select_nodes([dead, disabled], SelectionConfig(limit=5))
    assert sel.nodes == []
    assert sel.eligible == 0
    assert sel.membership_hash == ""
    assert sel.truncated is False


def test_deterministic_membership_hash_and_composition():
    nodes = [
        _n("v4", egress_type="native_ipv4", latency=200, region="us-west"),
        _n("w6", egress_type="warp_ipv6", latency=200, region="tokyo",
           exit_ip="2001:db8::1"),
    ]
    cfg = SelectionConfig(limit=5)
    a = select_nodes(nodes, cfg)
    b = select_nodes(list(reversed(nodes)), cfg)
    assert _names(a) == _names(b)
    assert a.membership_hash == b.membership_hash
    assert len(a.membership_hash) == 16
    assert a.composition["ipv4_capable"] == 1
    assert a.composition["egress_types"] == {"native_ipv4": 1, "warp_ipv6": 1}
    assert a.composition["regions"] == {"us-west": 1, "tokyo": 1}


def test_ipv4_capable_counts_verified_dotted_quad_exits():
    """egress_type is not the IPv4 signal: 1109 healthy clash_proxy rows carry a
    dotted-quad exit_ip in production. Counting only native_ipv4 under-reported
    the generation's IPv4 coverage by an order of magnitude."""
    clash_v4 = _n("clash-v4", egress_type="clash_proxy", latency=200,
                  exit_ip="198.51.100.44")
    clash_v6 = _n("clash-v6", egress_type="clash_proxy", latency=200,
                  exit_ip="2001:db8::44")
    warp = _n("warp", egress_type="warp_ipv6", latency=200, exit_ip="2001:db8::45")
    native = _n("native", egress_type="native_ipv4", latency=200, exit_ip="")

    sel = select_nodes([clash_v4, clash_v6, warp, native], SelectionConfig(limit=5))
    assert sel.composition["ipv4_capable"] == 2


def test_share_warp_guard_source_bucket_and_dual_cap_upgrade_swap():
    warp = _n("warp-node", egress_type="warp_ipv6", tags=["warp"], latency=200)
    warp_allow = _n("warp-allow", egress_type="warp_ipv6", tags=["warp", SHARE_ALLOW_TAG], latency=200)
    warp_deny = _n("warp-deny", egress_type="warp_ipv6", tags=[SHARE_ALLOW_TAG, SHARE_DENY_TAG], latency=200)
    assert is_node_export_shareable(warp, exclude_warp=False) is True
    assert is_node_export_shareable(warp, exclude_warp=True) is False
    assert is_node_export_shareable(warp_allow, exclude_warp=True) is True
    assert is_node_export_shareable(warp_deny, exclude_warp=True) is False

    assert source_bucket_of(_n("a", tags=["clash", "S12"], fault_domain="bridge")) == "sub:s12"
    assert source_bucket_of(_n("b", tags=["freebatch"], fault_domain="bridge")) == "sub:freebatch"
    assert source_bucket_of(_n("c", tags=["proxya"], fault_domain="bridge")) == "sub:proxya"
    assert source_bucket_of(_n("d", tags=["source:vendor-1"], fault_domain="bridge")) == "source:vendor-1"
    assert source_bucket_of(_n("e", tags=["clash"], fault_domain="bridge")) == "fd:bridge"

    # Source diversity splits a shared fault_domain across sources
    s8_a = _n("s8-a", region="jp", egress_type="clash_proxy", tags=["s8"], fault_domain="bridge", latency=500)
    s8_b = _n("s8-b", region="hk", egress_type="clash_proxy", tags=["s8"], fault_domain="bridge", latency=520)
    s28_a = _n("s28-a", region="jp", egress_type="clash_proxy", tags=["s28"], fault_domain="bridge", latency=530)
    s28_b = _n("s28-b", region="sg", egress_type="clash_proxy", tags=["s28"], fault_domain="bridge", latency=540)
    cfg_div = SelectionConfig(limit=4, fault_domain_cap=2, region_cap=2, max_new=2, use_source_diversity=True)
    gen1 = select_nodes([s8_a, s8_b, s28_a, s28_b], cfg_div)
    assert _names(gen1) == ["s8-a", "s8-b", "s28-a", "s28-b"]
    assert gen1.composition["sources"] == {"sub:s8": 2, "sub:s28": 2}

    # Simultaneous dual-cap swap: challenger is in sub:s8 AND region=jp (both at cap=2).
    # Must displace s8-a (which shares BOTH sub:s8 and jp) so both caps stay <= 2.
    s8_jp_fast = _n("s8-jp-fast", region="jp", egress_type="clash_proxy", tags=["s8"], fault_domain="bridge", latency=100)
    gen2 = select_nodes([s8_a, s8_b, s28_a, s28_b, s8_jp_fast], cfg_div, prev_names=gen1.names)
    assert set(_names(gen2)) == {"s8-jp-fast", "s8-b", "s28-a", "s28-b"}
    assert gen2.composition["sources"] == {"sub:s8": 2, "sub:s28": 2}
    assert gen2.composition["regions"]["jp"] == 2

    # When BOTH caps are full and NO single member shares both div_key and rk, challenger cannot swap in.
    # Setup: chosen = [s8@hk, s28@jp]; cap=1, reg_cap=1; challenger s8@jp hits both caps across two different incumbents.
    s8_hk = _n("s8-hk", region="hk", egress_type="clash_proxy", tags=["s8"], fault_domain="bridge", latency=500)
    s28_jp = _n("s28-jp", region="jp", egress_type="clash_proxy", tags=["s28"], fault_domain="bridge", latency=510)
    cfg_tight = SelectionConfig(limit=2, fault_domain_cap=1, region_cap=1, max_new=1, use_source_diversity=True)
    tight1 = select_nodes([s8_hk, s28_jp], cfg_tight)
    tight2 = select_nodes([s8_hk, s28_jp, s8_jp_fast], cfg_tight, prev_names=tight1.names)
    assert _names(tight2) == ["s8-hk", "s28-jp"]


def test_floor_bucket_matching_eu_us_and_exact_regions():
    floor_keys = ("hk", "jp", "sg", "us", "eu", "tw", "kr")
    assert floor_bucket_of("hongkong", floor_keys) == "hk"
    assert floor_bucket_of("tokyo", floor_keys) == "jp"
    assert floor_bucket_of("us", floor_keys) == "us"
    assert floor_bucket_of("us-west", floor_keys) == "us"
    assert floor_bucket_of("us-east", floor_keys) == "us"
    assert floor_bucket_of("us-central", floor_keys) == "us"
    assert floor_bucket_of("united-states", floor_keys) == "us"
    assert floor_bucket_of("eu", floor_keys) == "eu"
    assert floor_bucket_of("eu-west", floor_keys) == "eu"
    assert floor_bucket_of("germany", floor_keys) == "eu"
    assert floor_bucket_of("uk", floor_keys) == "eu"
    for iso in sorted(EU_REGION_CODES):
        assert floor_bucket_of(iso, floor_keys) == "eu", iso
    assert floor_bucket_of("ru", floor_keys) is None
    assert floor_bucket_of("au", floor_keys) is None
    assert floor_bucket_of("misc", floor_keys) is None
    assert floor_bucket_of("", floor_keys) is None
    assert is_misc_region("") is True
    assert is_misc_region("misc") is True
    assert is_misc_region("unknown") is True
    assert is_misc_region("us-west") is False


def test_us_starvation_regression_with_region_floors_and_misc_deprioritized():
    # 226 US-West nodes with slower EWMA band (67) vs 100+ faster APAC/misc nodes (92)
    nodes = []
    ip_seq = itertools.count(1)

    def _next_ip():
        idx = next(ip_seq)
        return f"198.{(idx // 250) + 51}.100.{idx % 250 + 1}"

    for i in range(226):
        nodes.append(
            _n(
                f"usw-{i:03d}",
                region="us-west",
                egress_type="clash_proxy",
                tags=["clash", f"s{(i % 6) + 1}"],
                latency=900 + (i % 50),
                latency_ewma=900 + (i % 50),
                exit_ip=_next_ip(),
            )
        )
    for reg, count in (("hk", 35), ("jp", 35), ("sg", 35), ("tw", 10), ("kr", 10)):
        for i in range(count):
            nodes.append(
                _n(
                    f"{reg}-{i:02d}",
                    region=reg,
                    egress_type="clash_proxy",
                    tags=["clash", f"s{(i % 6) + 1}"],
                    latency=120 + i,
                    latency_ewma=120 + i,
                    exit_ip=_next_ip(),
                )
            )
    for i, iso in enumerate(("de", "nl", "gb", "fr", "pl", "it", "es", "se", "ch", "fi")):
        nodes.append(
            _n(
                f"eu-{iso}",
                region=iso,
                egress_type="clash_proxy",
                tags=["clash", f"s{(i % 6) + 1}"],
                latency=850 + i,
                latency_ewma=850 + i,
                exit_ip=_next_ip(),
            )
        )
    for i in range(30):
        nodes.append(
            _n(
                f"misc-{i:02d}",
                region="misc",
                egress_type="clash_proxy",
                tags=["clash", f"s{(i % 6) + 1}"],
                latency=80 + i,
                latency_ewma=80 + i,
                exit_ip=_next_ip(),
            )
        )

    cfg = SelectionConfig(
        limit=100,
        min_score=65,
        fault_domain_cap=22,
        region_cap=20,
        max_new=15,
        use_source_diversity=True,
        region_floors={"hk": 10, "jp": 10, "sg": 10, "us": 10, "eu": 8, "tw": 4, "kr": 3},
        deprioritize_misc=True,
    )
    sel = select_nodes(nodes, cfg)
    assert len(sel.nodes) == 100
    floor_counts = {}
    for n in sel.nodes:
        fb = floor_bucket_of(n.region, cfg.region_floors.keys())
        if fb:
            floor_counts[fb] = floor_counts.get(fb, 0) + 1
    assert floor_counts["us"] >= 10
    assert floor_counts["eu"] >= 8
    assert floor_counts["hk"] >= 10
    assert floor_counts["jp"] >= 10
    assert floor_counts["sg"] >= 10
    assert floor_counts["tw"] >= 4
    assert floor_counts["kr"] >= 3
    assert all(not is_misc_region(n.region) for n in sel.nodes)


def test_pass3_hysteresis_protects_region_floors_across_buckets():
    us_nodes = [
        _n(f"us-{i}", region="us-west", latency=1500, fault_domain=f"fd-us-{i}")
        for i in range(3)
    ]  # score 67, at floor=3
    hk_nodes = [
        _n(f"hk-{i}", region="hk", latency=500, fault_domain=f"fd-hk-{i}")
        for i in range(7)
    ]  # score 83
    cfg = SelectionConfig(
        limit=10,
        fault_domain_cap=0,
        region_cap=0,
        max_new=3,
        region_floors={"us": 3},
    )
    gen1 = select_nodes(us_nodes + hk_nodes, cfg)
    assert sum(1 for n in gen1.nodes if n.region == "us-west") == 3

    # 1) Cross-bucket same-band challenger (sg score 83 > us score 67, but <= hk score 83):
    #    MUST NOT displace protected us nodes (score 67), and must NOT displace hk (equal band).
    sg_same = [_n("sg-same", region="sg", latency=400, fault_domain="fd-sg-0")]
    gen2_same = select_nodes(us_nodes + hk_nodes + sg_same, cfg, prev_names=gen1.names)
    assert set(_names(gen2_same)) == set(_names(gen1))
    assert gen2_same.newcomers == 0

    # 2) Cross-bucket superior challenger (sg score 92 > weakest displaceable hk score 83):
    #    Displaces hk-6 (NOT us), keeping us at floor=3!
    sg_fast = [_n("sg-fast", region="sg", latency=100, fault_domain="fd-sg-1")]
    gen2_fast = select_nodes(us_nodes + hk_nodes + sg_fast, cfg, prev_names=gen1.names)
    assert sum(1 for n in gen2_fast.nodes if n.region == "us-west") == 3
    assert "sg-fast" in _names(gen2_fast)
    assert len(gen2_fast.nodes) == 10

    # 3) Same-bucket superior challenger (us-fast score 92): CAN displace weakest us incumbent (score 67).
    us_fast = [_n("us-fast", region="us-west", latency=100, fault_domain="fd-us-new")]
    gen2_us = select_nodes(us_nodes + hk_nodes + us_fast, cfg, prev_names=gen1.names)
    assert sum(1 for n in gen2_us.nodes if n.region == "us-west") == 3
    assert "us-fast" in _names(gen2_us)

    # 4) Pass 3 cap-swap path also refuses to drop floor-protected member from another bucket.
    #    us nodes share fd="shared", jp nodes share fd="shared"; cap=5 (2 us + 3 jp).
    us_cap = [_n(f"usc-{i}", region="us-west", latency=1500, fault_domain="shared") for i in range(2)]
    jp_cap = [_n(f"jpc-{i}", region="jp", latency=500, fault_domain="shared") for i in range(3)]
    hk_free = [_n(f"hkf-{i}", region="hk", latency=400, fault_domain=f"fd-{i}") for i in range(3)]
    cfg_cap = SelectionConfig(
        limit=8,
        fault_domain_cap=5,
        max_new=2,
        region_floors={"us": 2, "jp": 3},
    )
    cap_gen1 = select_nodes(us_cap + jp_cap + hk_free, cfg_cap)
    # Challenger in fd="shared" and region="sg" (score 100): fd="shared" is full, and ALL 5
    # members in fd="shared" are at their floors (us=2, jp=3), so swap must NOT break floors.
    sg_blocked = [_n("sg-shared", region="sg", latency=50, fault_domain="shared")]
    cap_gen2 = select_nodes(us_cap + jp_cap + hk_free + sg_blocked, cfg_cap, prev_names=cap_gen1.names)
    assert set(_names(cap_gen2)) == set(_names(cap_gen1))


def test_deprioritize_misc_precedence_and_backfill():
    known = [
        _n(f"jp-{i}", region="jp", latency=1500, fault_domain=f"fd-jp-{i}")
        for i in range(3)
    ]  # score 67
    misc_fast = [
        _n(f"misc-{i}", region=reg, latency=80, fault_domain=f"fd-m-{i}")
        for i, reg in enumerate(("misc", "", "unknown", "misc"))
    ]  # score 100

    # With deprioritize_misc=False (legacy), misc_fast outranks known jp nodes
    legacy = select_nodes(known + misc_fast, SelectionConfig(limit=4, deprioritize_misc=False))
    assert all(is_misc_region(n.region) for n in legacy.nodes)

    # With deprioritize_misc=True, known-geo take precedence and misc backfills remaining slots
    deprio = select_nodes(known + misc_fast, SelectionConfig(limit=5, deprioritize_misc=True))
    assert [n.name for n in deprio.nodes[:3]] == ["jp-0", "jp-1", "jp-2"]
    assert len(deprio.nodes) == 5
    assert sum(1 for n in deprio.nodes if is_misc_region(n.region)) == 2

    # Warm sweep: when new known-geo nodes arrive, they reclaim slots from misc incumbents;
    # misc challenger cannot displace known-geo incumbent in Pass 3.
    more_jp = [_n(f"jp-new-{i}", region="jp", latency=1600, fault_domain=f"fd-jpn-{i}") for i in range(2)]
    warm = select_nodes(known + more_jp + misc_fast, SelectionConfig(limit=5, max_new=1, deprioritize_misc=True), prev_names=deprio.names)
    assert all(n.region == "jp" for n in warm.nodes)

    # Misc challenger (score 100) must not displace known-geo incumbent (score 67)
    extra_misc = [_n("misc-ultra", region="misc", latency=50, fault_domain="fd-mu")]
    stay = select_nodes(known + more_jp + extra_misc, SelectionConfig(limit=5, max_new=2, deprioritize_misc=True), prev_names=warm.names)
    assert all(n.region == "jp" for n in stay.nodes)
    assert "misc-ultra" not in _names(stay)


def test_share_strict_quality_bar_and_share_allow_exemption():
    good = _n("good", region="jp", egress_type="clash_proxy", latency=1800, exit_ip="198.51.100.1")
    too_slow = _n("too-slow", region="jp", egress_type="clash_proxy", latency=2200, exit_ip="198.51.100.2")
    res_ok = _n("res-ok", region="de", egress_type="clash_proxy", tags=["residential"], latency=3200, exit_ip="198.51.100.3")
    res_slow = _n("res-slow", region="de", egress_type="clash_proxy", tags=["residential"], latency=3800, exit_ip="198.51.100.4")
    no_exit = _n("no-exit", region="sg", egress_type="clash_proxy", latency=150, exit_ip="")
    flapping = _n("flapping", region="hk", egress_type="clash_proxy", latency=150, consecutive_failures=1, exit_ip="198.51.100.5")
    unprobed_lat = _n("no-lat", region="hk", egress_type="clash_proxy", latency=None, exit_ip="198.51.100.6")
    allow_slow = _n("allow-slow", region="tw", egress_type="clash_proxy", tags=[SHARE_ALLOW_TAG], latency=4200, exit_ip="198.51.100.7")
    allow_unprobed = _n("allow-nolan", region="kr", egress_type="clash_proxy", tags=[SHARE_ALLOW_TAG], latency=None, exit_ip="198.51.100.8")

    cfg = SelectionConfig(
        limit=20,
        min_score=50,
        exclude_residential=False,
        exclude_native=True,
        max_latency_ms=2000.0,
        residential_max_latency_ms=3500.0,
        require_exit_ip=True,
        max_consecutive_failures=0,
        every_region_min=0,
    )
    sel = select_nodes(
        [good, too_slow, res_ok, res_slow, no_exit, flapping, unprobed_lat, allow_slow, allow_unprobed],
        cfg,
    )
    assert set(_names(sel)) == {"good", "res-ok", "allow-slow", "allow-nolan"}
    # eligible counts base-eligible nodes (before strict latency split)
    assert sel.eligible == 7  # excludes no_exit and flapping


def test_cold_region_fallback_and_incumbent_hysteresis():
    jp_fast = _n("jp-fast", region="jp", egress_type="clash_proxy", latency=200)
    jp_slow = _n("jp-slow", region="jp", egress_type="clash_proxy", latency=2600)
    kz_slow_1 = _n("kz-slow-1", region="kz", egress_type="clash_proxy", latency=2800)
    kz_slow_2 = _n("kz-slow-2", region="kz", egress_type="clash_proxy", latency=2400)
    lv_slow = _n("lv-slow", region="lv", egress_type="clash_proxy", latency=3100)
    misc_slow = _n("misc-slow", region="misc", egress_type="clash_proxy", latency=2500)

    cfg = SelectionConfig(
        limit=20,
        min_score=65,
        exclude_native=True,
        every_region_min=1,
        max_latency_ms=2000.0,
        residential_max_latency_ms=3500.0,
        require_exit_ip=True,
        max_consecutive_failures=0,
    )
    # Cold start: jp covered by jp_fast (so jp_slow excluded); kz picks fastest (kz_slow_2);
    # lv picks lv_slow; misc_slow is NOT rescued because misc is excluded from region floors.
    gen1 = select_nodes(
        [jp_fast, jp_slow, kz_slow_1, kz_slow_2, lv_slow, misc_slow],
        cfg,
    )
    assert set(_names(gen1)) == {"jp-fast", "kz-slow-2", "lv-slow"}

    # Warm sweep: kz-slow-3 is slightly faster (2200ms) in same score-67 band -> incumbent kz-slow-2 stays!
    kz_slow_3 = _n("kz-slow-3", region="kz", egress_type="clash_proxy", latency=2200)
    gen2 = select_nodes(
        [jp_fast, kz_slow_1, kz_slow_2, kz_slow_3, lv_slow],
        cfg,
        prev_names=gen1.names,
    )
    assert set(_names(gen2)) == {"jp-fast", "kz-slow-2", "lv-slow"}


def test_rarest_first_pass08_and_pass4_every_region_protection():
    # Crowded s1 source hits fault_domain_cap=2 in jp, while cold 1-node kz also uses s1!
    # Pass 0.8 rarest-first must still reserve kz even though s1 reaches cap=2.
    jp_nodes = [
        _n(f"jp-{i}", region="jp", egress_type="clash_proxy", tags=["s1"], latency=100 + i)
        for i in range(4)
    ]
    sg_nodes = [
        _n(f"sg-{i}", region="sg", egress_type="clash_proxy", tags=[f"s{i + 2}"], latency=110 + i)
        for i in range(4)
    ]
    kz_only = _n("kz-only", region="kz", egress_type="clash_proxy", tags=["s1"], latency=1800)  # score 67

    cfg = SelectionConfig(
        limit=5,
        min_score=65,
        exclude_native=True,
        fault_domain_cap=2,
        use_source_diversity=True,
        every_region_min=1,
        max_new=2,
    )
    gen1 = select_nodes(jp_nodes + sg_nodes + [kz_only], cfg)
    assert len(gen1.nodes) == 5
    # All 3 regions present (kz was not starved by fault_domain_cap=2 on s1!)
    assert {n.region for n in gen1.nodes} == {"jp", "sg", "kz"}
    assert "kz-only" in _names(gen1)

    # Pass 4 protects kz-only (score 67) from a score-100 challenger in another region (tw),
    # displacing a redundant sg member instead — unless limit makes protection impossible.
    hk_ultra = _n("hk-ultra", region="hk", egress_type="clash_proxy", tags=["s9"], latency=50)
    gen2 = select_nodes(jp_nodes + sg_nodes + [kz_only, hk_ultra], cfg, prev_names=gen1.names)
    assert "kz-only" in _names(gen2)
    assert "hk-ultra" in _names(gen2)

    # Same-region superior upgrade CAN displace kz-only (67 -> 92)
    kz_fast = _n("kz-fast", region="kz", egress_type="clash_proxy", tags=["s10"], latency=100)
    gen3 = select_nodes(jp_nodes + sg_nodes + [kz_only, kz_fast], cfg, prev_names=gen1.names)
    assert "kz-fast" in _names(gen3)
    assert "kz-only" not in _names(gen3)


def test_cold_region_fallback_respects_5000ms_ceiling_and_exempts_share_allow():
    jp_fast = _n("jp-fast", region="jp", egress_type="clash_proxy", latency=200)
    lv_ok = _n("lv-ok", region="lv", egress_type="clash_proxy", latency=3100)
    za_too_slow = _n("za-slow", region="za", egress_type="clash_proxy", latency=6200)
    lt_allow_slow = _n(
        "lt-allow-slow",
        region="lt",
        egress_type="clash_proxy",
        tags=["share_allow"],
        latency=6200,
    )
    cfg = SelectionConfig(
        limit=20,
        min_score=45,
        exclude_native=True,
        every_region_min=1,
        max_latency_ms=2000.0,
        residential_max_latency_ms=3500.0,
        fallback_max_latency_ms=5000.0,
        require_exit_ip=True,
        max_consecutive_failures=0,
    )
    sel = select_nodes([jp_fast, lv_ok, za_too_slow, lt_allow_slow], cfg)
    assert set(_names(sel)) == {"jp-fast", "lv-ok", "lt-allow-slow"}


def test_exclude_fault_domains_and_exclude_node_names():
    good = _n("good-isp", region="us-west", egress_type="clash_proxy", fault_domain="huawei-teleapisub-bridge", latency=900)
    brd_only_region = _n("brd-kz", region="kz", egress_type="clash_proxy", fault_domain="sub-s16", latency=400)
    brd_allowed = _n("brd-allow", region="jp", egress_type="clash_proxy", fault_domain="sub-s16", tags=[SHARE_ALLOW_TAG], latency=500)
    cf_bad = _n("cf-bad", region="sg", egress_type="clash_proxy", fault_domain="huawei-teleapisub-bridge", latency=300)

    cfg = SelectionConfig(
        limit=20,
        min_score=65,
        exclude_native=True,
        every_region_min=1,
        max_latency_ms=1500.0,
        require_exit_ip=True,
        max_consecutive_failures=0,
        exclude_fault_domains=("sub-s16",),
        exclude_node_names=frozenset({"cf-bad"}),
    )
    sel = select_nodes([good, brd_only_region, brd_allowed, cf_bad], cfg)
    # brd-kz excluded even under every_region_min=1 fallback; share_allow overrides domain exclusion;
    # cf-bad excluded by TargetHealth bad set.
    assert set(_names(sel)) == {"good-isp", "brd-allow"}
