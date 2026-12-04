import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import {
  type RunDetail,
  type RunTimelineResponse,
  type TimelineTurn,
  useResource,
} from "../api";
import { CulpritsList } from "../components/CulpritsList";
import { FindingsList } from "../components/FindingsList";
import { Flamegraph } from "../components/Flamegraph";
import { HeroBudgetBar } from "../components/HeroBudgetBar";
import { StagePipeline } from "../components/StagePipeline";
import { TimelineChart } from "../components/TimelineChart";
import { VizTooltip, useTooltip } from "../components/Tooltip";
import { TurnDrawer } from "../components/TurnDrawer";
import {
  extractFlameStages,
  fmtPct,
  fmtTok,
  fmtUsd,
  orderedStages,
} from "../format";
import {
  COPY,
  type Lang,
  formatBustsCount,
  formatStagesCount,
  formatTurnsWord,
  stageLabel,
} from "../i18n";

interface Props {
  runId: number;
  lang: Lang;
}

export function ProfilerPage({ runId, lang }: Props) {
  const t = COPY[lang];
  const [activeStage, setActiveStage] = useState("all");
  const [burnView, setBurnView] = useState<"culprits" | "flame">("culprits");
  const [selectedTurn, setSelectedTurn] = useState<TimelineTurn | null>(null);
  const triggerRef = useRef<HTMLElement | null>(null);
  const { tooltip, handlers: tooltipHandlers } = useTooltip();

  const detailRes = useResource<RunDetail>(`/api/runs/${runId}`);
  const timelineRes = useResource<RunTimelineResponse>(`/api/runs/${runId}/timeline`);

  useEffect(() => {
    setActiveStage("all");
    setSelectedTurn(null);
  }, [runId]);

  const handleSelectTurn = useCallback(
    (turn: TimelineTurn, triggerEl: HTMLElement | null) => {
      triggerRef.current = triggerEl;
      setSelectedTurn(turn);
    },
    [],
  );

  const handleCloseDrawer = useCallback(() => {
    setSelectedTurn(null);
    const prev = triggerRef.current;
    triggerRef.current = null;
    if (prev && prev.isConnected) {
      prev.focus();
    }
  }, []);

  const flameStages = useMemo(() => {
    if (detailRes.status !== "ready") return [];
    return extractFlameStages(detailRes.data.flamegraph);
  }, [detailRes]);

  if (detailRes.status === "loading") {
    return <progress className="loading-bar" aria-label={t.loadingRun} />;
  }

  if (detailRes.status === "error") {
    return (
      <p className="alert-banner" role="alert">
        {t.errorRun} {detailRes.message}
      </p>
    );
  }

  const run = detailRes.data;
  const { metrics, budget_breakdown, waste_summary, culprits, findings } = run;
  const stageCount = orderedStages(Object.keys(run.stages)).length;
  const totalFindingsCount =
    findings.tool_output_explosion.length +
    findings.file_reread.length +
    findings.thrashing_loop.length +
    findings.schema_tax.length;
  const isClean =
    waste_summary.tokens === 0 &&
    metrics.cache_busts_count === 0 &&
    totalFindingsCount === 0;

  const wastePct =
    waste_summary.cost_usd !== null &&
    metrics.cost_usd !== null &&
    metrics.cost_usd > 0
      ? (waste_summary.cost_usd / metrics.cost_usd) * 100
      : metrics.total_tokens > 0
        ? (waste_summary.tokens / metrics.total_tokens) * 100
        : 0;

  const topCulprit = culprits[0] ?? null;

  const filteredFlameStages =
    activeStage === "all"
      ? flameStages
      : flameStages.filter((s) => s.key === activeStage);
  const flameRunTotal = run.flamegraph.quadratic_tokens;
  const flameScaleTotal =
    activeStage === "all"
      ? flameRunTotal
      : filteredFlameStages.reduce((acc, s) => acc + s.tokens, 0);

  const heroTitle = `${t.heroTitle} — #${run.id} · ${run.version ?? run.label}`;

  return (
    <>
      <div className={`tldr${isClean ? " good" : ""}`} data-status={isClean ? "clean" : "waste"}>
        {isClean ? (
          lang === "ru" ? (
            <>
              За <b>{metrics.turns} {formatTurnsWord(metrics.turns, lang)}</b> прогон потратил{" "}
              <b className="tabular">{fmtUsd(metrics.cost_usd)}</b> (
              {fmtTok(metrics.total_tokens)} {t.tokUnit}). Потерь от антипаттернов и слётов кэша
              не зафиксировано · попадания в кэш{" "}
              <b className="tabular">{fmtPct(metrics.cache_hit_percent)}</b>.
            </>
          ) : (
            <>
              Across <b>{metrics.turns} {formatTurnsWord(metrics.turns, lang)}</b>, this run spent{" "}
              <b className="tabular">{fmtUsd(metrics.cost_usd)}</b> (
              {fmtTok(metrics.total_tokens)} {t.tokUnit}). No waste findings or confirmed cache
              busts detected · cache hit rate{" "}
              <b className="tabular">{fmtPct(metrics.cache_hit_percent)}</b>.
            </>
          )
        ) : lang === "ru" ? (
          <>
            За <b>{metrics.turns} ходов</b> прогон потратил{" "}
            <b className="tabular">{fmtUsd(metrics.cost_usd)}</b> (
            {fmtTok(metrics.total_tokens)} {t.tokUnit}).
            {waste_summary.tokens > 0 ? (
              <>
                {" "}
                Около <b className="tabular">{wastePct.toFixed(0)}%</b> (
                {fmtUsd(waste_summary.cost_usd)}, {fmtTok(waste_summary.tokens)} {t.tokUnit})
                сгорело впустую.
              </>
            ) : null}
            {metrics.cache_busts_count > 0 ? (
              <>
                {" "}
                Зафиксировано <b>{formatBustsCount(metrics.cache_busts_count, lang)}</b>.
              </>
            ) : null}
            {topCulprit ? (
              <>
                {" "}
                Крупнейший потребитель: <code>{topCulprit.name}</code> (
                {fmtTok(topCulprit.direct_tokens)} × {topCulprit.turns_alive} ={" "}
                {fmtTok(topCulprit.quadratic_tokens)} {t.tokUnit},{" "}
                {topCulprit.run_percent.toFixed(0)}%) на этапе «
                {stageLabel(topCulprit.stage, lang)}».
              </>
            ) : null}
          </>
        ) : (
          <>
            Across <b>{metrics.turns} turns</b>, this run spent{" "}
            <b className="tabular">{fmtUsd(metrics.cost_usd)}</b> (
            {fmtTok(metrics.total_tokens)} {t.tokUnit}).
            {waste_summary.tokens > 0 ? (
              <>
                {" "}
                About <b className="tabular">{wastePct.toFixed(0)}%</b> (
                {fmtUsd(waste_summary.cost_usd)}, {fmtTok(waste_summary.tokens)} {t.tokUnit}) was
                avoidable waste.
              </>
            ) : null}
            {metrics.cache_busts_count > 0 ? (
              <>
                {" "}
                Recorded <b>{formatBustsCount(metrics.cache_busts_count, lang)}</b>.
              </>
            ) : null}
            {topCulprit ? (
              <>
                {" "}
                Top culprit: <code>{topCulprit.name}</code> (
                {fmtTok(topCulprit.direct_tokens)} × {topCulprit.turns_alive} ={" "}
                {fmtTok(topCulprit.quadratic_tokens)} {t.tokUnit},{" "}
                {topCulprit.run_percent.toFixed(0)}%) in {stageLabel(topCulprit.stage, lang)}.
              </>
            ) : null}
          </>
        )}
      </div>

      <HeroBudgetBar
        title={heroTitle}
        breakdown={budget_breakdown}
        totalTokens={metrics.total_tokens}
        lang={lang}
        tooltip={tooltipHandlers}
      />

      <div className="kpi-row">
        <div className="kpi-tile">
          <div className="kpi-label">{t.kpiSpent}</div>
          <div className="kpi-value tabular">
            {fmtTok(metrics.total_tokens)} {t.tokUnit}
          </div>
          <div className="kpi-sub tabular">{fmtUsd(metrics.cost_usd)}</div>
        </div>

        <div className={`kpi-tile${waste_summary.tokens > 0 ? " warn" : ""}`}>
          <div className="kpi-label">{t.kpiWasted}</div>
          <div className="kpi-value tabular">{wastePct.toFixed(0)}%</div>
          <div className="kpi-sub tabular">
            {fmtTok(waste_summary.tokens)} {t.tokUnit} · {fmtUsd(waste_summary.cost_usd)}
          </div>
        </div>

        <div className={`kpi-tile${metrics.cache_busts_count > 0 ? " warn" : ""}`}>
          <div className="kpi-label">{t.kpiCacheHit}</div>
          <div className="kpi-value tabular">{fmtPct(metrics.cache_hit_percent)}</div>
          <div className="kpi-sub">
            {metrics.cache_busts_count === 0
              ? t.bustsZero
              : formatBustsCount(metrics.cache_busts_count, lang)}
          </div>
        </div>

        <div className="kpi-tile">
          <div className="kpi-label">{t.kpiTurns}</div>
          <div className="kpi-value tabular">{metrics.turns}</div>
          <div className="kpi-sub">{formatStagesCount(stageCount, lang)}</div>
        </div>
      </div>

      <StagePipeline
        total={metrics}
        stages={run.stages}
        activeStage={activeStage}
        onSelect={setActiveStage}
        lang={lang}
      />

      <section className="card">
        <div className="card-head">
          <h2>{t.burnTitle}</h2>
          <div className="seg-btn-group" role="group" aria-label={t.burnTitle}>
            <button
              type="button"
              className={`seg-btn${burnView === "culprits" ? " active" : ""}`}
              aria-pressed={burnView === "culprits"}
              onClick={() => setBurnView("culprits")}
            >
              {t.viewCulprits}
            </button>
            <button
              type="button"
              className={`seg-btn${burnView === "flame" ? " active" : ""}`}
              aria-pressed={burnView === "flame"}
              onClick={() => setBurnView("flame")}
            >
              {t.viewFlame}
            </button>
          </div>
        </div>
        <p className="card-sub">{t.burnSub}</p>

        {burnView === "culprits" ? (
          <CulpritsList culprits={culprits} activeStage={activeStage} lang={lang} />
        ) : (
          <Flamegraph
            stages={filteredFlameStages}
            scaleTotal={flameScaleTotal}
            runTotal={flameRunTotal}
            clickable
            activeStage={activeStage}
            onSelectStage={setActiveStage}
            lang={lang}
            tooltip={tooltipHandlers}
          />
        )}
      </section>

      <section className="card">
        <div className="card-head">
          <h2>{t.timelineTitle}</h2>
          <span className="card-hint">{t.timelineHint}</span>
        </div>
        <p className="card-sub">{t.timelineSub}</p>

        {timelineRes.status === "loading" ? (
          <progress className="loading-bar" aria-label={t.loadingRun} />
        ) : timelineRes.status === "error" ? (
          <p className="alert-banner" role="alert">
            {timelineRes.message}
          </p>
        ) : (
          <TimelineChart
            turns={timelineRes.data.turns}
            activeStage={activeStage}
            selectedTurnId={selectedTurn?.id ?? null}
            onSelectTurn={handleSelectTurn}
            lang={lang}
            tooltip={tooltipHandlers}
          />
        )}
      </section>

      <section className="card">
        <div className="card-head">
          <h2>{t.findingsTitle}</h2>
        </div>
        <p className="card-sub">{t.findingsSub}</p>
        <FindingsList findings={findings} activeStage={activeStage} lang={lang} />
      </section>

      <TurnDrawer turn={selectedTurn} onClose={handleCloseDrawer} lang={lang} />
      <VizTooltip data={tooltip} />
    </>
  );
}
