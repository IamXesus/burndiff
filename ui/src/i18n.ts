export type Lang = "en" | "ru";
export type Theme = "dark" | "light";

export function safeStorageGet(key: string): string | null {
  try {
    return window.localStorage.getItem(key);
  } catch {
    return null;
  }
}

export function safeStorageSet(key: string, value: string): void {
  try {
    window.localStorage.setItem(key, value);
  } catch {
    // Storage unavailable (private mode / blocked site data)
  }
}

export function readInitialLang(): Lang {
  const saved = safeStorageGet("burndiff-lang");
  return saved === "ru" ? "ru" : "en";
}

export function readInitialTheme(): Theme {
  const saved = safeStorageGet("burndiff-theme");
  return saved === "light" ? "light" : "dark";
}

export function stageLabel(stage: string, lang: Lang): string {
  if (lang === "ru") {
    const ruMap: Record<string, string> = {
      plan: "План",
      dev: "Разработка",
      review: "Проверка",
      default: "По умолчанию",
    };
    if (stage in ruMap) return ruMap[stage];
  } else {
    const enMap: Record<string, string> = {
      plan: "Plan",
      dev: "Dev",
      review: "Review",
      default: "Default",
    };
    if (stage in enMap) return enMap[stage];
  }
  return stage ? stage[0].toUpperCase() + stage.slice(1) : stage;
}

export function categoryLabel(category: string, lang: Lang): string {
  const map: Record<string, Record<Lang, string>> = {
    file_read: { en: "File read", ru: "Чтение файла" },
    tool_result: { en: "Tool result", ru: "Результат тула" },
    tool_call: { en: "Tool call", ru: "Вызов тула" },
    tool_schema: { en: "Tool schema", ru: "Схема тула" },
    system: { en: "System prompt", ru: "Системный промпт" },
    msg: { en: "Messages", ru: "Сообщения" },
  };
  return map[category]?.[lang] ?? category;
}

export function bustReasonLabel(reason: string | null, lang: Lang): string {
  if (!reason) return "—";
  const map: Record<string, Record<Lang, string>> = {
    tool_order_changed: {
      en: "MCP/tool order changed",
      ru: "изменился порядок MCP-инструментов",
    },
    tools_changed: {
      en: "tool definitions changed",
      ru: "изменился список или схема инструментов",
    },
    system_changed: {
      en: "system prompt changed",
      ru: "изменился системный промпт",
    },
    prefix_changed: {
      en: "request prefix changed",
      ru: "изменился префикс запроса",
    },
    compaction_or_history_edit: {
      en: "history edited or compacted",
      ru: "изменилась история сообщений или произошло сжатие",
    },
    compaction: {
      en: "context compaction",
      ru: "сжатие контекста (compaction)",
    },
    ttl_expired: {
      en: "cache TTL expired",
      ru: "кэш протух по времени (истёк TTL)",
    },
    cached_content_changed: {
      en: "cachedContent resource changed",
      ru: "изменился ресурс cachedContent",
    },
    prefix_unavailable: {
      en: "cache prefix unavailable",
      ru: "кэш-префикс недоступен",
    },
    prefix_drift_unconfirmed: {
      en: "unconfirmed prefix drift",
      ru: "неподтверждённый сдвиг префикса",
    },
  };
  return map[reason]?.[lang] ?? (lang === "ru" ? "Причина неизвестна" : "Reason unknown");
}

const observations: Record<string, [string, string]> = {
  exact_read: ["Same content still in context", "То же содержимое ещё в контексте"],
  same_path: ["Same path, duplicate not verified", "Тот же путь, дубликат не подтверждён"],
  changed_args: ["Read arguments or range changed", "Изменились аргументы или диапазон чтения"],
  changed_content: ["File contents changed", "Содержимое файла изменилось"],
  after_compaction: ["Read after compaction", "Чтение после сжатия"],
  cross_session: ["Same path across sessions", "Один путь в разных сессиях"],
  duplicate_args: ["Repeated tool arguments", "Повтор аргументов инструмента"],
  consecutive_errors: ["Consecutive tool errors", "Серия ошибок инструмента"],
  large_direct: ["Large individual result", "Большой разовый ответ"],
  high_share: ["High cumulative share", "Высокая накопленная доля"],
  unused_schema: ["Unused tool schema", "Схема неиспользованного инструмента"],
};

export function observationLabel(reason: string | null | undefined, lang: Lang) {
  return observations[reason ?? ""]?.[lang === "ru" ? 1 : 0] ?? (lang === "ru" ? "Наблюдение" : "Observation");
}

export function detectorTagLabel(tag: string, lang: Lang): string {
  const map: Record<string, Record<Lang, string>> = {
    tool_output_explosion: { en: "Output explosion", ru: "Разрастание" },
    file_reread: { en: "Re-read", ru: "Повторное чтение" },
    thrashing_loop: { en: "Thrashing loop", ru: "Зацикливание" },
    schema_tax: { en: "Schema tax", ru: "Налог на схемы" },
  };
  return map[tag]?.[lang] ?? tag;
}

export function ruPlural(n: number, one: string, few: string, many: string): string {
  const abs = Math.abs(Math.round(n)) % 100;
  const mod10 = abs % 10;
  if (abs > 10 && abs < 20) return many;
  if (mod10 === 1) return one;
  if (mod10 >= 2 && mod10 <= 4) return few;
  return many;
}

export function formatStagesCount(n: number, lang: Lang): string {
  if (lang === "ru") {
    return `${n} ${ruPlural(n, "этап", "этапа", "этапов")}`;
  }
  return `${n} ${n === 1 ? "stage" : "stages"}`;
}

export function formatTurnsWord(n: number, lang: Lang): string {
  if (lang === "ru") {
    return ruPlural(n, "ход", "хода", "ходов");
  }
  return n === 1 ? "turn" : "turns";
}

export function formatBustsCount(n: number, lang: Lang): string {
  if (lang === "ru") {
    return `${n} ${ruPlural(n, "слёт кэша", "слёта кэша", "слётов кэша")}`;
  }
  return `${n} cache ${n === 1 ? "bust" : "busts"}`;
}

export function formatRunsCount(n: number, lang: Lang): string {
  if (lang === "ru") {
    return `${n} ${ruPlural(n, "прогон", "прогона", "прогонов")}`;
  }
  return `${n} ${n === 1 ? "run" : "runs"}`;
}

export const COPY = {
  en: {
    skipToContent: "Skip to main content",
    mainNav: "Primary",
    tabProfiler: "Profiler",
    tabCompare: "Compare",
    runSelectLabel: "Select run",
    langToggleLabel: "Switch language",
    themeToLight: "Switch to light theme",
    themeToDark: "Switch to dark theme",
    loadingRuns: "Loading runs",
    loadingRun: "Loading run details",
    loadingCompare: "Loading comparison",
    loadingTurn: "Loading turn details",
    errorRuns: "Could not load runs.",
    errorRun: "Could not load run details.",
    errorCompare: "Could not compare runs.",
    emptyTitle: "No runs yet",
    emptyBodyPrefix: "Start with",
    emptyBodyMid1: ", load a transcript with",
    emptyBodyMid2: ", or capture requests with",
    tokUnit: "tok",
    turnsShort: "turns",
    turnSingular: "turn",
    turnsPlural: "turns",
    stageSingular: "stage",
    stagesPlural: "stages",
    showAsTable: "Show as table",
    showMoreCulprits: (n: number) => `Show all ${n} items`,
    showLessCulprits: "Show top items",
    noDataStage: "No data for this stage.",
    noFindingsStage: "No findings for this stage.",
    noFindingsRun: "No waste findings detected in this run.",
    noFlameData: "No prompt block breakdown recorded for this run.",
    // Hero
    heroTitle: "Token budget",
    heroSub:
      "How this run's tokens were spent: cheap cache hits, full-price uncached + output tokens, and tokens recomputed after confirmed cache busts.",
    segCached: "Cached (cheap)",
    segUncachedOutput: "Uncached + Output",
    segBustRecomputed: "Cache-bust recomputed",
    tblSegCached: "Cached read",
    tblSegUncachedNonBust: "Uncached + Cache write (non-bust)",
    tblSegOutput: "Output",
    tblSegBust: "Cache-bust recomputed",
    colSegment: "Segment",
    colTokens: "Tokens",
    colShare: "Share",
    // KPIs
    kpiSpent: "Total spent",
    kpiWasted: "Wasted",
    kpiCacheHit: "Cache hit rate",
    kpiTurns: "Turns",
    bustsZero: "0 cache busts",
    bustsCount: (n: number) => `${n} cache ${n === 1 ? "bust" : "busts"}`,
    // Pipeline
    pipelineTitle: "Workflow stages",
    pipelineSub: "Click a stage to filter culprits, flamegraph, timeline, and findings below.",
    allStages: "All stages",
    // Burn breakdown
    burnTitle: "Where tokens went",
    burnSub:
      "List ordered by quadratic token burn. Flamegraph shows proportional token volume across stages and categories.",
    viewCulprits: "Top Culprits",
    viewFlame: "Flamegraph",
    flameScaleNote:
      "Top row — workflow stages. Bottom row — categories within each stage. Click a stage header to filter.",
    colStage: "Stage",
    colCategory: "Category",
    shareOfRun: "Share of run",
    costLabel: "Cost",
    // Timeline
    timelineTitle: "Tokens by turn & cache busts",
    timelineHint: "click any turn for details",
    timelineSub:
      "Each bar is one model call split into 4 non-overlapping buckets (cached read, cache write, uncached input, output). A red dot marks a confirmed cache bust.",
    timelineAria: "Run timeline in tokens by turn",
    segCacheRead: "Cached",
    segCacheWrite: "Cache write",
    segUncached: "Uncached",
    segOutput: "Output",
    segBustDot: "● cache bust",
    colTurn: "Turn",
    colTotal: "Total",
    colCacheStatus: "Cache bust",
    noneText: "none",
    // Drawer
    drawerClose: "Close turn details",
    drawerTurnTitle: (n: number) => `Turn ${n}`,
    drawerSessionCall: (sid: number, idx: number) => `session #${sid} · call #${idx + 1}`,
    kvCached: "Cached",
    kvCacheWrite: "Cache write",
    kvUncached: "Uncached",
    kvOutput: "Output",
    kvTotal: "Total",
    kvCost: "Cost",
    kvModel: "Model",
    kvStage: "Stage",
    kvLatency: "Latency",
    drawerBustTitle: "Cache bust confirmed",
    drawerReason: "reason",
    drawerPath: "path",
    drawerWasted: (tok: string, cost: string) =>
      `Wasted ${tok} cached tokens (${cost}) — recomputed at full price.`,
    drawerDriftTitle: "Prefix drift unconfirmed",
    drawerDriftBody:
      "Prefix drift unconfirmed — insufficient cache baseline (<1,024 tokens) or provider usage; no waste counted",
    drawerFirstTurn: "First turn of session",
    drawerNoBust: "No cache bust recorded",
    drawerDiffHeading: "What changed",
    drawerDiffAria: "Unified diff of request prefix",
    // Findings
    findingsTitle: "What to fix",
    findingsSub: "Four automatic detectors with estimated token and cost savings for each finding.",
    findingTypeExplosion: "Tool output explosion",
    findingTypeReread: "File re-read",
    findingTypeThrashing: "Thrashing loop",
    findingTypeSchema: "Schema tax",
    findingSavePrefix: "Estimated savings:",
    // Compare
    compareWorkflow: "Workflow",
    compareAllWorkflows: "All runs",
    compareBaseline: "Baseline",
    compareCandidate: "Candidate",
    compareOptVersions: "Versions",
    compareOptRuns: "Individual runs",
    compareQuestion: "Did the changes help?",
    compareNeedTwo: "At least two runs are required to compare.",
    compareNeedTwoInFlow: (flow: string) =>
      `Workflow "${flow}" has fewer than 2 runs — select another workflow or "All runs" to compare.`,
    compareMedian: "Median",
    compareP90: "p90",
    compareGroupScope: (statLabel: string, aCount: string, bCount: string) =>
      `${statLabel} across group · baseline ${aCount} vs candidate ${bCount}`,
    verdictTokens: "Tokens",
    verdictCost: "Cost",
    verdictCacheHit: "Cache hit rate",
    verdictBusts: "Cache busts",
    ppUnit: "pp",
    bustsEliminated: "eliminated completely",
    pairedTitle: "By stage",
    pairedSub: "Gray — baseline, green — improved candidate, red — regression. Shorter means cheaper.",
    pairedBaseLegend: "baseline",
    pairedCandLegend: "candidate",
    driversTitle: "Top change drivers",
    driversSub: "Leaf blocks contributing the largest token and cost deltas.",
    driversSubGroup:
      "Leaf blocks by median delta across runs (independent of the Median/p90 toggle above).",
    noDrivers: "No leaf-level token differences detected.",
    flamesTitle: "Side-by-side flamegraphs (same scale)",
    flamesSub:
      "Both flamegraphs share one scale (max of baseline and candidate): narrower width reflects genuine token reduction.",
    flamesSubGroup: (aCount: string, bCount: string) =>
      `Same scale over summed group totals (baseline: sum across ${aCount}; candidate: sum across ${bCount}). Narrower width reflects smaller group total, not necessarily lower per-run burn when group sizes differ.`,
    flameSumAcross: (count: string) => `sum across ${count}`,
    metricsTitle: "Detailed metrics",
    colMetric: "Metric",
    colDelta: "Δ",
    metricTotalTokens: "Total tokens",
    metricCost: "Cost",
    metricCacheHit: "Cache hit rate",
    metricBusts: "Cache busts",
    metricTurns: "Turns",
    metricAvgTurnCost: "Avg cost / turn",
    metricCached: "Cached read",
    metricUncached: "Uncached input",
    metricCacheWrite: "Cache write",
    metricOutput: "Output",
    metricRereads: "Same-path re-reads",
  },
  ru: {
    skipToContent: "Перейти к основному содержимому",
    mainNav: "Основная навигация",
    tabProfiler: "Профайлер",
    tabCompare: "Сравнение",
    runSelectLabel: "Выбор прогона",
    langToggleLabel: "Переключить язык",
    themeToLight: "Переключить на светлую тему",
    themeToDark: "Переключить на тёмную тему",
    loadingRuns: "Загрузка прогонов",
    loadingRun: "Загрузка данных прогона",
    loadingCompare: "Загрузка сравнения",
    loadingTurn: "Загрузка деталей хода",
    errorRuns: "Не удалось загрузить прогоны.",
    errorRun: "Не удалось загрузить данные прогона.",
    errorCompare: "Не удалось выполнить сравнение.",
    emptyTitle: "Прогонов пока нет",
    emptyBodyPrefix: "Начните с",
    emptyBodyMid1: ", импортируйте лог через",
    emptyBodyMid2: " или перехватите запросы через",
    tokUnit: "ток",
    turnsShort: "ход.",
    turnSingular: "ход",
    turnsPlural: "ходов",
    stageSingular: "этап",
    stagesPlural: "этапов",
    showAsTable: "Показать таблицей",
    showMoreCulprits: (n: number) => `Показать все (${n})`,
    showLessCulprits: "Свернуть список",
    noDataStage: "Для этого этапа данных нет.",
    noFindingsStage: "Для этого этапа находок нет.",
    noFindingsRun: "Проблем с потерями токенов в этом прогоне не найдено.",
    noFlameData: "Для этого прогона нет разбивки по блокам промпта.",
    // Hero
    heroTitle: "Бюджет токенов",
    heroSub:
      "Как распределились токены этого прогона: что досталось из кэша дёшево, что пришлось платить по полной, и что сгорело впустую из-за слётов кэша.",
    segCached: "Из кэша (дёшево)",
    segUncachedOutput: "Без кэша + Выход",
    segBustRecomputed: "Сгорело впустую (кэш слетел)",
    tblSegCached: "Из кэша (cached read)",
    tblSegUncachedNonBust: "Без кэша + запись в кэш (без слётов)",
    tblSegOutput: "Выход (output)",
    tblSegBust: "Пересчитано из-за слёта кэша",
    colSegment: "Сегмент",
    colTokens: "Токены",
    colShare: "Доля",
    // KPIs
    kpiSpent: "Всего потрачено",
    kpiWasted: "Сгорело впустую",
    kpiCacheHit: "Попадания в кэш",
    kpiTurns: "Ходов",
    bustsZero: "0 слётов кэша",
    bustsCount: (n: number) => `${n} слётов кэша`,
    // Pipeline
    pipelineTitle: "Этапы воркфлоу",
    pipelineSub:
      "Клик по этапу фильтрует всё ниже — виновников, флеймграф, таймлайн ходов и находки — только по нему.",
    allStages: "Все этапы",
    // Burn breakdown
    burnTitle: "Куда ушли токены",
    burnSub:
      "Список — по убыванию. Флеймграф — ширина прямоугольника = количество токенов: чем крупнее, тем дороже.",
    viewCulprits: "Главные виновники",
    viewFlame: "Флеймграф",
    flameScaleNote:
      "Верхний ряд — этапы воркфлоу. Нижний ряд — категории внутри этапа. Клик по этапу = тот же фильтр, что и в пайплайне выше.",
    colStage: "Этап",
    colCategory: "Категория",
    shareOfRun: "Доля от прогона",
    costLabel: "Стоимость",
    // Timeline
    timelineTitle: "Токены по ходам и слёты кэша",
    timelineHint: "клик по ходу — подробности",
    timelineSub:
      "Каждый столбик — один вызов модели (4 непересекающихся сегмента: кэш, запись в кэш, без кэша, выход). Красная точка сверху значит подтверждённый слёт кэша.",
    timelineAria: "Таймлайн токенов по ходам прогона",
    segCacheRead: "Из кэша",
    segCacheWrite: "Запись в кэш",
    segUncached: "Без кэша",
    segOutput: "Выход",
    segBustDot: "● слёт кэша",
    colTurn: "Ход",
    colTotal: "Всего",
    colCacheStatus: "Слёт кэша",
    noneText: "нет",
    // Drawer
    drawerClose: "Закрыть панель хода",
    drawerTurnTitle: (n: number) => `Ход ${n}`,
    drawerSessionCall: (sid: number, idx: number) => `сессия #${sid} · вызов #${idx + 1}`,
    kvCached: "Из кэша",
    kvCacheWrite: "Запись в кэш",
    kvUncached: "Без кэша (по полной цене)",
    kvOutput: "Выход (ответ модели)",
    kvTotal: "Всего токенов",
    kvCost: "Стоимость хода",
    kvModel: "Модель",
    kvStage: "Этап",
    kvLatency: "Задержка",
    drawerBustTitle: "Кэш слетел",
    drawerReason: "причина",
    drawerPath: "путь",
    drawerWasted: (tok: string, cost: string) =>
      `Потеряно ${tok} ток из кэша (${cost}) — их пришлось пересчитать заново по полной цене.`,
    drawerDriftTitle: "Сдвиг префикса не подтверждён",
    drawerDriftBody:
      "Сдвиг префикса не подтверждён — недостаточно базы кэша ≥1024 ток или usage провайдера; потери не засчитаны",
    drawerFirstTurn: "Первый ход сессии",
    drawerNoBust: "Слёт кэша не зафиксирован",
    drawerDiffHeading: "Что изменилось",
    drawerDiffAria: "Unified diff префикса запроса",
    // Findings
    findingsTitle: "Что чинить",
    findingsSub:
      "Четыре типичные проблемы, которые burndiff находит автоматически, с оценкой экономии по каждой.",
    findingTypeExplosion: "Разрастание вывода",
    findingTypeReread: "Повторное чтение файла",
    findingTypeThrashing: "Зацикливание",
    findingTypeSchema: "Налог на схемы тулов",
    findingSavePrefix: "Оценка экономии:",
    // Compare
    compareWorkflow: "Воркфлоу",
    compareAllWorkflows: "Все прогоны",
    compareBaseline: "База",
    compareCandidate: "Кандидат",
    compareOptVersions: "Версии",
    compareOptRuns: "Отдельные прогоны",
    compareQuestion: "Помогли ли изменения?",
    compareNeedTwo: "Для сравнения нужно минимум два прогона.",
    compareNeedTwoInFlow: (flow: string) =>
      `В воркфлоу «${flow}» меньше двух прогонов — выберите другой воркфлоу или «Все прогоны».`,
    compareMedian: "Медиана",
    compareP90: "p90",
    compareGroupScope: (statLabel: string, aCount: string, bCount: string) =>
      `${statLabel} по группе · база ${aCount} vs кандидат ${bCount}`,
    verdictTokens: "Токены",
    verdictCost: "Стоимость",
    verdictCacheHit: "Попадания в кэш",
    verdictBusts: "Слёты кэша",
    ppUnit: "п.п.",
    bustsEliminated: "устранены полностью",
    pairedTitle: "По этапам",
    pairedSub:
      "Серый — было (база), зелёный — улучшение, красный — регрессия. Короче — значит дешевле.",
    pairedBaseLegend: "база",
    pairedCandLegend: "кандидат",
    driversTitle: "Главные причины изменений",
    driversSub: "Листовые блоки, давшие наибольший вклад в изменение токенов и стоимости.",
    driversSubGroup:
      "Листовые блоки по медианной дельте между прогонами (не зависит от переключателя Медиана/p90 выше).",
    noDrivers: "Различий по листовым блокам не обнаружено.",
    flamesTitle: "Флеймграфы рядом (один масштаб)",
    flamesSub:
      "Оба графика нарисованы в одном масштабе (по максимуму из базы и кандидата): физическая ширина пропорциональна объёму токенов.",
    flamesSubGroup: (aCount: string, bCount: string) =>
      `Один масштаб по сумме всех прогонов в группе (база: сумма по ${aCount}; кандидат: сумма по ${bCount}). При разном числе прогонов ширина показывает сумму группы, а не расход одного прогона.`,
    flameSumAcross: (count: string) => `сумма по ${count}`,
    metricsTitle: "Подробные метрики",
    colMetric: "Метрика",
    colDelta: "Δ",
    metricTotalTokens: "Всего токенов",
    metricCost: "Стоимость",
    metricCacheHit: "Попадания в кэш",
    metricBusts: "Слёты кэша",
    metricTurns: "Ходов",
    metricAvgTurnCost: "Средняя стоимость хода",
    metricCached: "Из кэша",
    metricUncached: "Без кэша",
    metricCacheWrite: "Запись в кэш",
    metricOutput: "Выход",
    metricRereads: "Чтения по тому же пути",
  },
} as const;

export const DASHBOARD = {
  en: {
    overview: "Overview", runs: "Sessions", contextView: "Context", compare: "Compare", outcomes: "Deliveries", filters: "Filters",
    tools: "Tools",
    versions: "Runs and versions", cohorts: "Cohorts",
    source: "Source", model: "Model", period: "Period", all: "All",
    hideNoise: "Hide background and single-turn runs", dark: "Dark", light: "Light", theme: "Theme",
    allTime: "All time", hour24: "Last 24 hours", day7: "Last 7 days", day30: "Last 30 days",
    overviewIntro: "Token usage, cache efficiency, and spend across your workflow runs.",
    runsIntro: "Open a run to review its sessions, tool calls and results in order.",
    tokens: "Tokens", totalTokens: "Total tokens", spend: "Total spend", turns: "Turns",
    cacheHit: "Cache hit", cacheBust: "Cache bust", busts: "Cache busts",
    cached: "Cached", uncached: "Uncached", output: "Output", partial: "Partial",
    unpriced: "Unpriced turns", mix: "Token breakdown", trend: "Usage over time",
    topRuns: "Top runs", highestCost: "Highest cost", mostWaste: "Most waste",
    wasteTitle: "Estimated savings", waste: "Potential savings", savings: "Potential savings",
    run: "Run", stages: "Stages", sessions: "Sessions", lastActivity: "Last activity", replay: "Session Replay",
    searchRuns: "Search runs…", searchTrace: "Search trace…", empty: "No runs match these filters.",
    emptyTrace: "No trace entries match.", emptySeries: "No dated turns in this period.",
    clear: "Clear filters", loading: "Loading…", failed: "Could not load data.", retry: "Retry",
    whatif: "What-if", xray: "Context X-Ray", waterfall: "Trace Waterfall", flamegraph: "Flamegraph (Icicle)", findings: "Findings",
    inspector: "Inspector", payload: "Payload & Output", diff: "Cache Diff", close: "Close inspector",
    expand: "Expand", collapse: "Collapse", expandAll: "Expand all", collapseAll: "Collapse all",
    navigate: "Navigate", closeShort: "Close", noPayload: "No payload recorded for this turn.",
    noDiff: "No cache diff recorded for this turn.", chooseTurn: "Select a turn to inspect its payload.",
    error: "Error", compaction: "Compaction", duration: "Duration", started: "Started",
    context: "Context ID", input: "Input", status: "Status", kind: "Kind", traceEntry: "Trace entry",
    truncated: "Preview limited to 16 KB", date: "Time", noRecorded: "—",
    task: "Task", stage: "Stage", session: "Session", turn: "Turn", op: "Operation",
    shell: "Shell", mcp: "MCP", file_read: "File read", image: "Image", thinking: "Thinking",
    exec: "Exec operation", tool_call: "Tool call", tool_result: "Tool output", msg: "Message",
    tool_schema: "Tool schema", request: "Request", response: "Response",
  },
  ru: {
    overview: "Обзор", runs: "Сессии", contextView: "Контекст", compare: "Сравнение", outcomes: "Поставки", filters: "Фильтры",
    tools: "Инструменты",
    versions: "Прогоны и версии", cohorts: "Выборки",
    source: "Источник", model: "Модель", period: "Период", all: "Все",
    hideNoise: "Скрыть фоновые и одноходовые прогоны", dark: "Тёмная", light: "Светлая", theme: "Тема",
    allTime: "Всё время", hour24: "Последние 24 часа", day7: "Последние 7 дней", day30: "Последние 30 дней",
    overviewIntro: "Расход токенов, эффективность кэша и стоимость прогонов.",
    runsIntro: "Откройте прогон, чтобы посмотреть его сессии, вызовы и результаты по порядку.",
    tokens: "Токены", totalTokens: "Всего токенов", spend: "Стоимость", turns: "Ходы",
    cacheHit: "Попадания в кэш", cacheBust: "Сброс кэша", busts: "Сбросы кэша",
    cached: "Из кэша", uncached: "Вне кэша", output: "Вывод", partial: "Частично",
    unpriced: "Ходы без тарифа", mix: "Структура токенов", trend: "Расход по времени",
    topRuns: "Прогоны с наибольшим расходом", highestCost: "По стоимости", mostWaste: "По потерям",
    wasteTitle: "Оценка экономии", waste: "Возможная экономия", savings: "Возможная экономия",
    run: "Прогон", stages: "Этапы", sessions: "Сессии", lastActivity: "Последний ход", replay: "Хронология сессии",
    searchRuns: "Поиск прогонов…", searchTrace: "Поиск в трассе…", empty: "Нет прогонов по этим фильтрам.",
    emptyTrace: "Подходящих записей нет.", emptySeries: "За этот период нет ходов с датой.",
    clear: "Сбросить фильтры", loading: "Загрузка…", failed: "Не удалось загрузить данные.", retry: "Повторить",
    whatif: "Что если", xray: "Состав контекста", waterfall: "Трассировка", flamegraph: "Флеймграф (Icicle)", findings: "Находки",
    inspector: "Инспектор", payload: "Запрос и вывод", diff: "Различия кэша", close: "Закрыть инспектор",
    expand: "Развернуть", collapse: "Свернуть", expandAll: "Развернуть всё", collapseAll: "Свернуть всё",
    navigate: "Навигация", closeShort: "Закрыть", noPayload: "У этого хода нет сохранённого содержимого.",
    noDiff: "Для этого хода нет сохранённой разницы кэша.", chooseTurn: "Выберите ход, чтобы посмотреть его содержимое.",
    error: "Ошибка", compaction: "Сжатие контекста", duration: "Длительность", started: "Начало",
    context: "ID контекста", input: "Ввод", status: "Статус", kind: "Тип", traceEntry: "Запись трассировки",
    truncated: "Превью ограничено 16 КБ", date: "Время", noRecorded: "—",
    task: "Задача", stage: "Этап", session: "Сессия", turn: "Ход", op: "Операция",
    shell: "Команда", mcp: "MCP", file_read: "Чтение файла", image: "Изображение", thinking: "Рассуждение",
    exec: "Операция exec", tool_call: "Вызов инструмента", tool_result: "Результат инструмента", msg: "Сообщение",
    tool_schema: "Схема инструмента", request: "Запрос", response: "Ответ",
  },
} as const;

export function operationLabel(kind: string, lang: Lang): string {
  const words = DASHBOARD[lang];
  return Object.hasOwn(words, kind) ? words[kind as keyof typeof words] : kind;
}
