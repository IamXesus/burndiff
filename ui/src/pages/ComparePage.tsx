import { ReadError } from "../components/ReadError";
import { useId, useMemo, useState } from "react";
import { type Comparison, type Run, type Statistic, useResource } from "../api";
import { Flamegraph } from "../components/Flamegraph";
import { VizTooltip, useTooltip } from "../components/Tooltip";
import {
  LEGEND_CATEGORIES,
  categoryColor,
  extractFlameStages,
  fmtInt,
  fmtPct,
  fmtSignedTok,
  fmtSignedUsd,
  fmtTok,
  fmtUsd,
  orderedStages,
  runOptionLabel,
  statNumber,
} from "../format";
import { COPY, DASHBOARD, type Lang, categoryLabel, formatRunsCount, stageLabel } from "../i18n";

interface Props {
  runs: Run[];
  lang: Lang;
}

interface RefOption {
  value: string;
  label: string;
}

interface SelectableGroups {
  versions: RefOption[];
  runs: RefOption[];
  allValues: string[];
  defaults: [string, string];
}

function buildSelectableGroups(
  pool: Run[],
  allowVersions: boolean,
  lang: Lang,
): SelectableGroups {
  const runOptions: RefOption[] = pool.map((r) => ({
    value: String(r.id),
    label: runOptionLabel(r),
  }));

  const versionOptions: RefOption[] = [];
  if (allowVersions) {
    const counts = new Map<string, number>();
    for (const run of pool) {
      if (run.version) {
        counts.set(run.version, (counts.get(run.version) ?? 0) + 1);
      }
    }
    const poolRunIds = new Set<number>();
    for (const run of pool) {
      for (const id of run.run_ids) poolRunIds.add(id);
    }

    for (const [ver, count] of counts.entries()) {
      // Backend resolves numeric refs as run_id before version; skip colliding numeric versions.
      const collidesWithId = /^\d+$/.test(ver) && poolRunIds.has(Number(ver));
      if (collidesWithId) continue;
      versionOptions.push({
        value: ver,
        label: count > 1 ? `${ver} (${formatRunsCount(count, lang)})` : ver,
      });
    }
  }

  const allValues = [
    ...versionOptions.map((o) => o.value),
    ...runOptions.map((o) => o.value),
  ];

  const defaults: [string, string] =
    versionOptions.length >= 2
      ? [versionOptions[0].value, versionOptions[1].value]
      : [runOptions[0]?.value ?? "", runOptions[1]?.value ?? runOptions[0]?.value ?? ""];

  return { versions: versionOptions, runs: runOptions, allValues, defaults };
}

type VerdictKind = "improvement" | "regression" | "mixed" | "neutral";

function computeVerdict(
  dTok: number | null,
  dCost: number | null,
): VerdictKind {
  const tokDir = dTok === null || dTok === 0 ? 0 : dTok < 0 ? -1 : 1;
  const costDir = dCost === null || dCost === 0 ? 0 : dCost < 0 ? -1 : 1;
  if ((tokDir < 0 && costDir > 0) || (tokDir > 0 && costDir < 0)) {
    return "mixed";
  }
  if (tokDir > 0 || costDir > 0) {
    return "regression";
  }
  if (tokDir < 0 || costDir < 0) {
    return "improvement";
  }
  return "neutral";
}

export function ComparePage({ runs, lang }: Props) {
  const t = COPY[lang];
  const flowSelectId = useId();
  const baseSelectId = useId();
  const candSelectId = useId();
  const { tooltip, handlers: tooltipHandlers } = useTooltip();

  const flows = useMemo(
    () =>
      Array.from(
        new Set(runs.map((r) => r.flow).filter((f): f is string => Boolean(f))),
      ),
    [runs],
  );

  const [selectedFlow, setSelectedFlow] = useState<string>(() => {
    const comparable = flows.find(
      (flow) => runs.filter((r) => r.flow === flow).length >= 2,
    );
    return comparable ?? "__all__";
  });
  const [stat, setStat] = useState<Statistic>("median");

  const pool = useMemo(
    () =>
      selectedFlow === "__all__"
        ? runs
        : runs.filter((r) => r.flow === selectedFlow),
    [runs, selectedFlow],
  );

  const effectiveFlow = selectedFlow === "__all__" ? null : selectedFlow;

  const groups = useMemo(
    () => buildSelectableGroups(pool, effectiveFlow !== null, lang),
    [pool, effectiveFlow, lang],
  );

  const [baseRef, setBaseRef] = useState<string>(() => groups.defaults[0]);
  const [candRef, setCandRef] = useState<string>(() => groups.defaults[1]);

  const effectiveBaseRef = groups.allValues.includes(baseRef)
    ? baseRef
    : groups.defaults[0];
  const effectiveCandRef = groups.allValues.includes(candRef)
    ? candRef
    : groups.defaults[1];

  const hasEnoughInScope = pool.length >= 2;

  const queryPath = useMemo(() => {
    if (!hasEnoughInScope || !effectiveBaseRef || !effectiveCandRef) return null;
    const params = new URLSearchParams({ a: effectiveBaseRef, b: effectiveCandRef });
    if (effectiveFlow) params.set("flow", effectiveFlow);
    return `/api/compare?${params.toString()}`;
  }, [hasEnoughInScope, effectiveBaseRef, effectiveCandRef, effectiveFlow]);

  const cmpRes = useResource<Comparison>(queryPath);
  const cmp = cmpRes.status === "ready" ? cmpRes.data : null;

  const flameAStages = useMemo(
    () => (cmp ? extractFlameStages(cmp.flamegraphs?.a) : []),
    [cmp],
  );
  const flameBStages = useMemo(
    () => (cmp ? extractFlameStages(cmp.flamegraphs?.b) : []),
    [cmp],
  );

  if (runs.length < 2) {
    return (
      <section className="card empty-card">
        <h1>{t.tabCompare}</h1>
        <p>{t.compareNeedTwo}</p>
      </section>
    );
  }

  const val = (
    bucket: Record<string, Comparison["a"][string]> | undefined,
    key: string,
  ): number | null => statNumber(bucket?.[key], stat);

  const aTok = cmp ? val(cmp.a, "total_tokens") : null;
  const bTok = cmp ? val(cmp.b, "total_tokens") : null;
  const dTok = cmp ? val(cmp.delta, "total_tokens") : null;

  const aCost = cmp ? val(cmp.a, "cost_usd") : null;
  const bCost = cmp ? val(cmp.b, "cost_usd") : null;
  const hasUnpriced = (statNumber(cmp?.a.unpriced_turns, "p90") ?? 0) > 0
    || (statNumber(cmp?.b.unpriced_turns, "p90") ?? 0) > 0;
  const dCost = cmp ? val(cmp.delta, "cost_usd") : null;

  const aCache = cmp ? val(cmp.a, "cache_hit_percent") : null;
  const bCache = cmp ? val(cmp.b, "cache_hit_percent") : null;
  const dCache = cmp ? val(cmp.delta, "cache_hit_percent") : null;

  const aBusts = cmp ? val(cmp.a, "cache_busts_count") : null;
  const bBusts = cmp ? val(cmp.b, "cache_busts_count") : null;
  const dBusts = cmp ? val(cmp.delta, "cache_busts_count") : null;

  const aTurns = cmp ? val(cmp.a, "turns") : null;
  const bTurns = cmp ? val(cmp.b, "turns") : null;
  const dTurns = cmp ? val(cmp.delta, "turns") : null;

  const tokPctDelta =
    aTok !== null && aTok > 0 && dTok !== null ? (dTok / aTok) * 100 : null;
  const costPctDelta =
    aCost !== null && aCost > 0 && dCost !== null ? (dCost / aCost) * 100 : null;

  const verdict = computeVerdict(dTok, dCost);
  const verdictClass =
    verdict === "improvement"
      ? "tldr good"
      : verdict === "mixed"
        ? "tldr mixed"
        : verdict === "neutral"
          ? "tldr neutral"
          : "tldr";

  const stages = cmp ? orderedStages(Object.keys(cmp.stages)) : [];
  const maxStageTok = Math.max(
    1,
    ...stages.flatMap((s) => {
      const m = cmp?.stages[s];
      return [val(m?.a, "total_tokens") ?? 0, val(m?.b, "total_tokens") ?? 0];
    }),
  );

  const totalFlameA = cmp?.flamegraphs?.a?.quadratic_tokens ?? 0;
  const totalFlameB = cmp?.flamegraphs?.b?.quadratic_tokens ?? 0;
  const flameScaleTotal = Math.max(totalFlameA, totalFlameB, 1);

  const avgCostA =
    aCost !== null && aTurns !== null && aTurns > 0 ? aCost / aTurns : null;
  const avgCostB =
    bCost !== null && bTurns !== null && bTurns > 0 ? bCost / bTurns : null;
  const avgCostDelta =
    avgCostA !== null && avgCostB !== null ? avgCostB - avgCostA : null;

  const topDriver = cmp?.top_drivers?.[0] ?? null;
  const aRunsCount = cmp ? formatRunsCount(cmp.a_run_ids.length, lang) : "";
  const bRunsCount = cmp ? formatRunsCount(cmp.b_run_ids.length, lang) : "";
  const statLabel = stat === "median" ? t.compareMedian : t.compareP90;

  const signPct = (pct: number | null) => {
    if (pct === null) return "—";
    if (pct === 0) return "0.0%";
    return `${pct > 0 ? "+" : "−"}${Math.abs(pct).toFixed(1)}%`;
  };

  const deltaClass = (
    delta: number | null,
    higherIsBetter: boolean | null,
  ): string => {
    if (delta === null || delta === 0 || higherIsBetter === null) return "";
    const good = higherIsBetter ? delta > 0 : delta < 0;
    return good ? "delta-good" : "delta-bad";
  };

  const verdictValueClass = (
    delta: number | null,
    higherIsBetter: boolean,
  ): string => {
    if (delta === null || delta === 0) return "verdict-value tabular";
    const good = higherIsBetter ? delta > 0 : delta < 0;
    return `verdict-value tabular ${good ? "good" : "bad"}`;
  };

  const renderRefOptions = () => (
    <>
      {groups.versions.length > 0 ? (
        <optgroup label={t.compareOptVersions}>
          {groups.versions.map((opt) => (
            <option key={`v:${opt.value}`} value={opt.value}>
              {opt.label}
            </option>
          ))}
        </optgroup>
      ) : null}
      <optgroup label={t.compareOptRuns}>
        {groups.runs.map((opt) => (
          <option key={`r:${opt.value}`} value={opt.value}>
            {opt.label}
          </option>
        ))}
      </optgroup>
    </>
  );

  const metricRows: {
    label: string;
    a: string;
    b: string;
    deltaText: string;
    deltaVal: number | null;
    higherIsBetter: boolean | null;
  }[] = cmp
    ? [
        {
          label: t.metricTotalTokens,
          a: fmtTok(aTok),
          b: fmtTok(bTok),
          deltaText: fmtSignedTok(dTok),
          deltaVal: dTok,
          higherIsBetter: false,
        },
        {
          label: t.metricCost,
          a: fmtUsd(aCost),
          b: fmtUsd(bCost),
          deltaText: fmtSignedUsd(dCost),
          deltaVal: dCost,
          higherIsBetter: false,
        },
        {
          label: t.metricCacheHit,
          a: fmtPct(aCache),
          b: fmtPct(bCache),
          deltaText:
            dCache === null
              ? "—"
              : `${dCache > 0 ? "+" : dCache < 0 ? "−" : ""}${Math.abs(dCache).toFixed(1)} ${t.ppUnit}`,
          deltaVal: dCache,
          higherIsBetter: true,
        },
        {
          label: t.metricBusts,
          a: aBusts === null ? "—" : String(Math.round(aBusts)),
          b: bBusts === null ? "—" : String(Math.round(bBusts)),
          deltaText:
            dBusts === null
              ? "—"
              : `${dBusts > 0 ? "+" : dBusts < 0 ? "−" : ""}${Math.abs(Math.round(dBusts))}`,
          deltaVal: dBusts,
          higherIsBetter: false,
        },
        {
          label: t.metricTurns,
          a: aTurns === null ? "—" : String(Math.round(aTurns)),
          b: bTurns === null ? "—" : String(Math.round(bTurns)),
          deltaText:
            dTurns === null
              ? "—"
              : `${dTurns > 0 ? "+" : dTurns < 0 ? "−" : ""}${Math.abs(Math.round(dTurns))}`,
          deltaVal: dTurns,
          higherIsBetter: null,
        },
        {
          label: t.metricAvgTurnCost,
          a: fmtUsd(avgCostA),
          b: fmtUsd(avgCostB),
          deltaText: fmtSignedUsd(avgCostDelta),
          deltaVal: avgCostDelta,
          higherIsBetter: false,
        },
        {
          label: t.metricCached,
          a: fmtTok(val(cmp.a, "cached_tokens")),
          b: fmtTok(val(cmp.b, "cached_tokens")),
          deltaText: fmtSignedTok(val(cmp.delta, "cached_tokens")),
          deltaVal: val(cmp.delta, "cached_tokens"),
          higherIsBetter: true,
        },
        {
          label: t.metricUncached,
          a: fmtTok(val(cmp.a, "uncached_tokens")),
          b: fmtTok(val(cmp.b, "uncached_tokens")),
          deltaText: fmtSignedTok(val(cmp.delta, "uncached_tokens")),
          deltaVal: val(cmp.delta, "uncached_tokens"),
          higherIsBetter: false,
        },
        {
          label: t.metricCacheWrite,
          a: fmtTok(val(cmp.a, "cache_write_tokens")),
          b: fmtTok(val(cmp.b, "cache_write_tokens")),
          deltaText: fmtSignedTok(val(cmp.delta, "cache_write_tokens")),
          deltaVal: val(cmp.delta, "cache_write_tokens"),
          higherIsBetter: false,
        },
        {
          label: t.metricOutput,
          a: fmtTok(val(cmp.a, "output_tokens")),
          b: fmtTok(val(cmp.b, "output_tokens")),
          deltaText: fmtSignedTok(val(cmp.delta, "output_tokens")),
          deltaVal: val(cmp.delta, "output_tokens"),
          higherIsBetter: false,
        },
        {
          label: t.metricRereads,
          a: fmtInt(val(cmp.a, "re_reads"), lang),
          b: fmtInt(val(cmp.b, "re_reads"), lang),
          deltaText:
            val(cmp.delta, "re_reads") === null
              ? "—"
              : `${(val(cmp.delta, "re_reads") ?? 0) > 0 ? "+" : (val(cmp.delta, "re_reads") ?? 0) < 0 ? "−" : ""}${Math.abs(Math.round(val(cmp.delta, "re_reads") ?? 0))}`,
          deltaVal: val(cmp.delta, "re_reads"),
          higherIsBetter: false,
        },
      ]
    : [];

  return (
    <>
      <header className="screen-heading"><h1>{t.tabCompare}</h1></header>
      <section className="card">
        <div className="selector-row">
          <div className="selector-group">
            <label htmlFor={flowSelectId}>{t.compareWorkflow}</label>
            <select
              id={flowSelectId}
              className="run-select"
              value={selectedFlow}
              onChange={(e) => {
                setSelectedFlow(e.target.value);
                setBaseRef("");
                setCandRef("");
              }}
            >
              {flows.map((flow) => (
                <option key={flow} value={flow}>
                  {flow}
                </option>
              ))}
              <option value="__all__">{t.compareAllWorkflows}</option>
            </select>
          </div>

          {hasEnoughInScope ? (
            <>
              <div className="selector-group">
                <label htmlFor={baseSelectId}>{t.compareBaseline}</label>
                <select
                  id={baseSelectId}
                  className="run-select"
                  value={effectiveBaseRef}
                  onChange={(e) => setBaseRef(e.target.value)}
                >
                  {renderRefOptions()}
                </select>
              </div>

              <span className="arrow" aria-hidden="true">
                →
              </span>

              <div className="selector-group">
                <label htmlFor={candSelectId}>{t.compareCandidate}</label>
                <select
                  id={candSelectId}
                  className="run-select"
                  value={effectiveCandRef}
                  onChange={(e) => setCandRef(e.target.value)}
                >
                  {renderRefOptions()}
                </select>
              </div>
            </>
          ) : null}

          {cmp?.mode === "group" ? (
            <div className="seg-btn-group" role="group" aria-label="Aggregation statistic">
              <button
                type="button"
                className={`seg-btn${stat === "median" ? " active" : ""}`}
                aria-pressed={stat === "median"}
                onClick={() => setStat("median")}
              >
                {t.compareMedian}
              </button>
              <button
                type="button"
                className={`seg-btn${stat === "p90" ? " active" : ""}`}
                aria-pressed={stat === "p90"}
                onClick={() => setStat("p90")}
              >
                {t.compareP90}
              </button>
            </div>
          ) : null}
        </div>
        <h2 style={{ marginBottom: 0 }}>{t.compareQuestion}</h2>
      </section>

      {!hasEnoughInScope ? (
        <section className="card">
          <p className="muted-note" role="status">
            {effectiveFlow ? t.compareNeedTwoInFlow(effectiveFlow) : t.compareNeedTwo}
          </p>
        </section>
      ) : null}

      {hasEnoughInScope && cmpRes.status === "loading" ? (
        <progress className="loading-bar" aria-label={t.loadingCompare} />
      ) : null}

      {hasEnoughInScope && cmpRes.status === "error" ? (
        <ReadError error={cmpRes} lang={lang} area={t.errorCompare} />
      ) : null}

      {hasEnoughInScope && cmp ? (
        <>
          {hasUnpriced && (
            <p className="compare-pricing" role="status">
              <span className="badge amber">{DASHBOARD[lang].partial}</span> {DASHBOARD[lang].unpriced}
            </p>
          )}
          <div className={verdictClass} data-verdict={verdict}>
            {verdict === "neutral" ? (
              lang === "ru" ? (
                <>
                  Без изменений между <b>{cmp.a_ref}</b> и <b>{cmp.b_ref}</b>: токены{" "}
                  <b className="tabular">{signPct(tokPctDelta)}</b> ({fmtSignedTok(dTok)}) и
                  стоимость <b className="tabular">{signPct(costPctDelta)}</b> (
                  {fmtSignedUsd(dCost)}). Попадания в кэш: {fmtPct(aCache)} → {fmtPct(bCache)},
                  слёты кэша: {aBusts ?? "—"} → {bBusts ?? "—"}.
                </>
              ) : (
                <>
                  No net change between <b>{cmp.a_ref}</b> and <b>{cmp.b_ref}</b>: tokens{" "}
                  <b className="tabular">{signPct(tokPctDelta)}</b> ({fmtSignedTok(dTok)}) and cost{" "}
                  <b className="tabular">{signPct(costPctDelta)}</b> ({fmtSignedUsd(dCost)}). Cache
                  hit rate: {fmtPct(aCache)} → {fmtPct(bCache)}; cache busts: {aBusts ?? "—"} →{" "}
                  {bBusts ?? "—"}.
                </>
              )
            ) : verdict === "mixed" ? (
              lang === "ru" ? (
                <>
                  Смешанный результат для <b>{cmp.b_ref}</b>: токены{" "}
                  {(dTok ?? 0) < 0 ? "снизились" : "выросли"} на{" "}
                  <b className="tabular">{signPct(tokPctDelta)}</b> ({fmtSignedTok(dTok)}), но
                  стоимость {(dCost ?? 0) > 0 ? "выросла" : "снизилась"} на{" "}
                  <b className="tabular">{signPct(costPctDelta)}</b> ({fmtSignedUsd(dCost)}).
                  Попадания в кэш: {fmtPct(aCache)} → {fmtPct(bCache)}, слёты кэша:{" "}
                  {aBusts ?? "—"} → {bBusts ?? "—"}.
                  {topDriver ? (
                    <>
                      {" "}
                      Главный фактор: <code>{topDriver.name}</code> (
                      {fmtSignedTok(topDriver.quadratic_tokens)} {t.tokUnit}).
                    </>
                  ) : null}
                </>
              ) : (
                <>
                  Mixed result for <b>{cmp.b_ref}</b>: tokens{" "}
                  {(dTok ?? 0) < 0 ? "decreased" : "increased"} by{" "}
                  <b className="tabular">{signPct(tokPctDelta)}</b> ({fmtSignedTok(dTok)}), while
                  cost {(dCost ?? 0) > 0 ? "increased" : "decreased"} by{" "}
                  <b className="tabular">{signPct(costPctDelta)}</b> ({fmtSignedUsd(dCost)}). Cache
                  hit rate: {fmtPct(aCache)} → {fmtPct(bCache)}; cache busts: {aBusts ?? "—"} →{" "}
                  {bBusts ?? "—"}.
                  {topDriver ? (
                    <>
                      {" "}
                      Top driver: <code>{topDriver.name}</code> (
                      {fmtSignedTok(topDriver.quadratic_tokens)} {t.tokUnit}).
                    </>
                  ) : null}
                </>
              )
            ) : verdict === "regression" ? (
              lang === "ru" ? (
                <>
                  Регрессия. Кандидат <b>{cmp.b_ref}</b> расходует больше: токены{" "}
                  <b className="tabular">{signPct(tokPctDelta)}</b> ({fmtSignedTok(dTok)}) и
                  стоимость <b className="tabular">{signPct(costPctDelta)}</b> (
                  {fmtSignedUsd(dCost)}). Попадания в кэш: {fmtPct(aCache)} → {fmtPct(bCache)},
                  слёты кэша: {aBusts ?? "—"} → {bBusts ?? "—"}.
                  {topDriver ? (
                    <>
                      {" "}
                      Главный фактор: <code>{topDriver.name}</code> (
                      {fmtSignedTok(topDriver.quadratic_tokens)} {t.tokUnit}).
                    </>
                  ) : null}
                </>
              ) : (
                <>
                  Regression detected. Candidate <b>{cmp.b_ref}</b> uses more: tokens{" "}
                  <b className="tabular">{signPct(tokPctDelta)}</b> ({fmtSignedTok(dTok)}) and cost{" "}
                  <b className="tabular">{signPct(costPctDelta)}</b> ({fmtSignedUsd(dCost)}). Cache
                  hit rate: {fmtPct(aCache)} → {fmtPct(bCache)}; cache busts: {aBusts ?? "—"} →{" "}
                  {bBusts ?? "—"}.
                  {topDriver ? (
                    <>
                      {" "}
                      Top driver: <code>{topDriver.name}</code> (
                      {fmtSignedTok(topDriver.quadratic_tokens)} {t.tokUnit}).
                    </>
                  ) : null}
                </>
              )
            ) : lang === "ru" ? (
              <>
                Да, помогли. Кандидат <b>{cmp.b_ref}</b> снижает расход: токены{" "}
                <b className="tabular">{signPct(tokPctDelta)}</b> ({fmtSignedTok(dTok)}) и
                стоимость <b className="tabular">{signPct(costPctDelta)}</b> (
                {fmtSignedUsd(dCost)}). Попадания в кэш: {fmtPct(aCache)} → {fmtPct(bCache)},
                слёты кэша: {aBusts ?? "—"} → {bBusts ?? "—"}.
                {topDriver ? (
                  <>
                    {" "}
                    Главный драйвер: <code>{topDriver.name}</code> (
                    {fmtSignedTok(topDriver.quadratic_tokens)} {t.tokUnit}).
                  </>
                ) : null}
              </>
            ) : (
              <>
                Yes, changes helped. Candidate <b>{cmp.b_ref}</b> reduces burn: tokens{" "}
                <b className="tabular">{signPct(tokPctDelta)}</b> ({fmtSignedTok(dTok)}) and cost{" "}
                <b className="tabular">{signPct(costPctDelta)}</b> ({fmtSignedUsd(dCost)}). Cache
                hit rate moved from {fmtPct(aCache)} to {fmtPct(bCache)}, and cache busts went from{" "}
                {aBusts ?? "—"} to {bBusts ?? "—"}.
                {topDriver ? (
                  <>
                    {" "}
                    Main driver: <code>{topDriver.name}</code> (
                    {fmtSignedTok(topDriver.quadratic_tokens)} {t.tokUnit}).
                  </>
                ) : null}
              </>
            )}
          </div>

          <section className="card">
            {cmp.mode === "group" ? (
              <p className="card-sub">
                {t.compareGroupScope(statLabel, aRunsCount, bRunsCount)}
              </p>
            ) : null}
            <div className="verdict-grid">
              <div className="verdict-tile">
                <div className="verdict-label">{t.verdictTokens}</div>
                <div className={verdictValueClass(dTok, false)}>{signPct(tokPctDelta)}</div>
                <div className="verdict-sub tabular">
                  {fmtSignedTok(dTok)} ({fmtTok(aTok)} → {fmtTok(bTok)})
                </div>
              </div>

              <div className="verdict-tile">
                <div className="verdict-label">{t.verdictCost}</div>
                <div className={verdictValueClass(dCost, false)}>{signPct(costPctDelta)}</div>
                <div className="verdict-sub tabular">
                  {fmtSignedUsd(dCost)} ({fmtUsd(aCost)} → {fmtUsd(bCost)})
                </div>
              </div>

              <div className="verdict-tile">
                <div className="verdict-label">{t.verdictCacheHit}</div>
                <div className={verdictValueClass(dCache, true)}>
                  {fmtPct(aCache)} → {fmtPct(bCache)}
                </div>
                <div className="verdict-sub tabular">
                  {dCache === null
                    ? "—"
                    : `${dCache > 0 ? "+" : dCache < 0 ? "−" : ""}${Math.abs(dCache).toFixed(1)} ${t.ppUnit}`}
                </div>
              </div>

              <div className="verdict-tile">
                <div className="verdict-label">{t.verdictBusts}</div>
                <div className={verdictValueClass(dBusts, false)}>
                  {aBusts ?? "—"} → {bBusts ?? "—"}
                </div>
                <div className="verdict-sub tabular">
                  {bBusts === 0 && (aBusts ?? 0) > 0
                    ? t.bustsEliminated
                    : dBusts === null
                      ? "—"
                      : `${dBusts > 0 ? "+" : dBusts < 0 ? "−" : ""}${Math.abs(Math.round(dBusts))}`}
                </div>
              </div>
            </div>
          </section>

          <section className="card">
            <div className="card-head">
              <h2>
                {t.pairedTitle}: {cmp.a_ref} vs {cmp.b_ref}
              </h2>
            </div>
            <p className="card-sub">{t.pairedSub}</p>

            <div>
              {stages.map((stage) => {
                const sm = cmp.stages[stage];
                const sa = val(sm.a, "total_tokens") ?? 0;
                const sb = val(sm.b, "total_tokens") ?? 0;
                const regressed = sb > sa;
                return (
                  <div className="paired-row" key={stage}>
                    <div className="paired-label" title={stageLabel(stage, lang)}>
                      {stageLabel(stage, lang)}
                    </div>
                    <div className="paired-bars">
                      <div className="paired-bar-track">
                        <div
                          className="paired-bar-fill"
                          style={{
                            width: `${(sa / maxStageTok) * 100}%`,
                            background: "var(--text-muted)",
                          }}
                        />
                      </div>
                      <div className="paired-bar-track">
                        <div
                          className="paired-bar-fill"
                          style={{
                            width: `${(sb / maxStageTok) * 100}%`,
                            background: regressed ? "var(--critical)" : "var(--good)",
                          }}
                        />
                      </div>
                    </div>
                    <div className="paired-meta tabular">
                      {fmtTok(sa)} → {fmtTok(sb)} {t.tokUnit}
                    </div>
                  </div>
                );
              })}
            </div>

            <div className="legend-row">
              <div className="legend-item">
                <span
                  className="legend-swatch"
                  style={{ background: "var(--text-muted)" }}
                  aria-hidden="true"
                />
                <span>
                  {cmp.a_ref} · {t.pairedBaseLegend}
                </span>
              </div>
              <div className="legend-item">
                <span
                  className="legend-swatch"
                  style={{ background: "var(--good)" }}
                  aria-hidden="true"
                />
                <span>
                  {cmp.b_ref} · {t.pairedCandLegend}
                </span>
              </div>
            </div>

            <details className="table-toggle">
              <summary>{t.showAsTable}</summary>
              <div className="table-scroll">
                <table className="data-table">
                  <thead>
                    <tr>
                      <th scope="col">{t.colStage}</th>
                      <th scope="col" className="num">
                        {cmp.a_ref}
                      </th>
                      <th scope="col" className="num">
                        {cmp.b_ref}
                      </th>
                      <th scope="col" className="num">
                        {t.colDelta}
                      </th>
                    </tr>
                  </thead>
                  <tbody>
                    {stages.map((stage) => {
                      const sm = cmp.stages[stage];
                      const sa = val(sm.a, "total_tokens");
                      const sb = val(sm.b, "total_tokens");
                      const sd = val(sm.delta, "total_tokens");
                      return (
                        <tr key={stage}>
                          <th scope="row">{stageLabel(stage, lang)}</th>
                          <td className="num tabular">{fmtInt(sa, lang)}</td>
                          <td className="num tabular">{fmtInt(sb, lang)}</td>
                          <td className={`num tabular ${deltaClass(sd, false)}`}>
                            {sd === null
                              ? "—"
                              : `${sd > 0 ? "+" : sd < 0 ? "−" : ""}${fmtInt(Math.abs(sd), lang)}`}
                          </td>
                        </tr>
                      );
                    })}
                  </tbody>
                </table>
              </div>
            </details>
          </section>

          <section className="card">
            <div className="card-head">
              <h2>{t.driversTitle}</h2>
            </div>
            <p className="card-sub">
              {cmp.mode === "group" ? t.driversSubGroup : t.driversSub}
            </p>

            {cmp.top_drivers.length === 0 ? (
              <p className="muted-note">{t.noDrivers}</p>
            ) : (
              <div>
                {cmp.top_drivers.map((driver, idx) => {
                  const isBad = driver.quadratic_tokens > 0;
                  return (
                    <div
                      className="driver-row"
                      key={`${driver.stage}:${driver.category}:${driver.name}:${idx}`}
                    >
                      <div className="driver-path">
                        <b>{stageLabel(driver.stage, lang)}</b> →{" "}
                        <b>{categoryLabel(driver.category, lang)}</b> → {driver.name}
                      </div>
                      <div className={`driver-delta tabular ${isBad ? "bad" : "good"}`}>
                        {fmtSignedTok(driver.quadratic_tokens)} {t.tokUnit} /{" "}
                        {fmtSignedUsd(driver.quadratic_cost_usd)}
                      </div>
                    </div>
                  );
                })}
              </div>
            )}
          </section>

          <section className="card">
            <div className="card-head">
              <h2>{t.flamesTitle}</h2>
            </div>
            <p className="card-sub">
              {cmp.mode === "group"
                ? t.flamesSubGroup(aRunsCount, bRunsCount)
                : t.flamesSub}
            </p>
            <div className="cmp-flames">
              <div className="cmp-flame-col">
                <h3>
                  {cmp.a_ref} · {t.pairedBaseLegend}
                  {cmp.mode === "group" ? ` · ${t.flameSumAcross(aRunsCount)}` : ""} (
                  {fmtTok(totalFlameA)} {t.tokUnit})
                </h3>
                <Flamegraph
                  stages={flameAStages}
                  scaleTotal={flameScaleTotal}
                  runTotal={totalFlameA}
                  outerPctOfContainer={(totalFlameA / flameScaleTotal) * 100}
                  clickable={false}
                  showLegend={false}
                  showTable={false}
                  showNote={false}
                  lang={lang}
                  tooltip={tooltipHandlers}
                />
              </div>
              <div className="cmp-flame-col">
                <h3>
                  {cmp.b_ref} · {t.pairedCandLegend}
                  {cmp.mode === "group" ? ` · ${t.flameSumAcross(bRunsCount)}` : ""} (
                  {fmtTok(totalFlameB)} {t.tokUnit})
                </h3>
                <Flamegraph
                  stages={flameBStages}
                  scaleTotal={flameScaleTotal}
                  runTotal={totalFlameB}
                  outerPctOfContainer={(totalFlameB / flameScaleTotal) * 100}
                  clickable={false}
                  showLegend={false}
                  showTable={false}
                  showNote={false}
                  lang={lang}
                  tooltip={tooltipHandlers}
                />
              </div>
            </div>
            <div className="flame-legend">
              {LEGEND_CATEGORIES.map((catKey) => (
                <div className="legend-item" key={catKey}>
                  <span
                    className="legend-swatch"
                    style={{ background: categoryColor(catKey) }}
                    aria-hidden="true"
                  />
                  <span>{categoryLabel(catKey, lang)}</span>
                </div>
              ))}
            </div>
          </section>

          <section className="card">
            <div className="card-head">
              <h2>{t.metricsTitle}</h2>
              {cmp.mode === "group" ? (
                <span className="card-hint">
                  {t.compareGroupScope(statLabel, aRunsCount, bRunsCount)}
                </span>
              ) : null}
            </div>
            <div className="table-scroll">
              <table className="data-table">
                <thead>
                  <tr>
                    <th scope="col">{t.colMetric}</th>
                    <th scope="col" className="num">
                      {cmp.a_ref}
                    </th>
                    <th scope="col" className="num">
                      {cmp.b_ref}
                    </th>
                    <th scope="col" className="num">
                      {t.colDelta}
                    </th>
                  </tr>
                </thead>
                <tbody>
                  {metricRows.map((row) => (
                    <tr key={row.label}>
                      <th scope="row">{row.label}</th>
                      <td className="num tabular">{row.a}</td>
                      <td className="num tabular">{row.b}</td>
                      <td
                        className={`num tabular ${deltaClass(row.deltaVal, row.higherIsBetter)}`}
                      >
                        {row.deltaText}
                      </td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
          </section>
        </>
      ) : null}

      <VizTooltip data={tooltip} />
    </>
  );
}
