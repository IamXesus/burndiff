import { DASHBOARD, type Lang } from "../i18n";

export function HotkeysBar({ lang, onExpand, onCollapse, onClose }: {
  lang: Lang; onExpand: () => void; onCollapse: () => void; onClose: () => void;
}) {
  const t = DASHBOARD[lang];
  return <footer className="hotkeys">
    <span><kbd>↑</kbd><kbd>↓</kbd> {t.navigate}</span>
    <button type="button" onClick={onExpand}><kbd>E</kbd> {t.expandAll}</button>
    <button type="button" onClick={onCollapse}><kbd>W</kbd> {t.collapseAll}</button>
    <button type="button" onClick={onClose}><kbd>Esc</kbd> {t.closeShort}</button>
  </footer>;
}
