// Source: awesome-ui v3.19.0 llms.txt #33
import React, { useMemo, useState } from "react";
import { UiIcon, UiIconName } from "./UiIcon";

export interface DataTableColumn {
  key: string;
  label: string;
  align?: "left" | "center" | "right";
  width?: string;
}

export type DataTableRow = Record<string, string | number | boolean | null | undefined>;

export interface DataTableAction {
  label: string;
  icon?: UiIconName;
  onClick: (row: DataTableRow) => void;
}

export interface DataTableProps {
  columns: DataTableColumn[];
  rows: DataTableRow[];
  selectable?: boolean;
  onSort?: (key: string, direction: "asc" | "desc") => void;
  actions?: DataTableAction[];
  emptyText?: string;
  /** column keys whose cells are inline-editable (click to edit, Enter/blur commits, Esc cancels) */
  editableColumns?: string[];
  /** fired on commit with the row's original index in `rows`, column key, new value and the row itself */
  onCellCommit?: (rowIndex: number, key: string, value: string, row: DataTableRow) => void;
  /** optional row click callback */
  onRowClick?: (row: DataTableRow, rowIndex: number) => void;
  className?: string;
}

const alignClass = (align?: DataTableColumn["align"]) =>
  align === "right" ? "text-right" : align === "center" ? "text-center" : "text-left";

export const DataTable: React.FC<DataTableProps> = ({
  columns,
  rows,
  selectable = false,
  onSort,
  actions = [],
  emptyText = "暂无数据",
  editableColumns = [],
  onCellCommit,
  onRowClick,
  className = "",
}) => {
  const [sortKey, setSortKey] = useState<string | null>(null);
  const [sortDir, setSortDir] = useState<"asc" | "desc">("asc");
  const [selected, setSelected] = useState<Set<number>>(new Set());
  const [edits, setEdits] = useState<Record<number, Record<string, string>>>({});
  const [editing, setEditing] = useState<{ rowIndex: number; key: string; draft: string } | null>(null);
  const editingRef = React.useRef(editing);
  editingRef.current = editing;

  const isEditable = (key: string) => editableColumns.includes(key);

  const startEdit = (rowIndex: number, key: string, current: string) => {
    setEditing({ rowIndex, key, draft: current });
  };

  const commitEdit = () => {
    const cur = editingRef.current;
    if (!cur) return;
    editingRef.current = null;
    setEditing(null);
    setEdits((prev) => ({ ...prev, [cur.rowIndex]: { ...prev[cur.rowIndex], [cur.key]: cur.draft } }));
    const row = rows[cur.rowIndex];
    onCellCommit?.(cur.rowIndex, cur.key, cur.draft, row);
  };

  const cancelEdit = () => {
    editingRef.current = null;
    setEditing(null);
  };

  const sortedRows = useMemo(() => {
    if (onSort || !sortKey) return rows;
    return [...rows].sort((a, b) => {
      const av = a[sortKey];
      const bv = b[sortKey];
      if (av === bv) return 0;
      const result = String(av ?? "") > String(bv ?? "") ? 1 : -1;
      return sortDir === "asc" ? result : -result;
    });
  }, [rows, sortKey, sortDir, onSort]);

  const toggleSort = (key: string) => {
    const nextDir = sortKey === key && sortDir === "asc" ? "desc" : "asc";
    setSortKey(key);
    setSortDir(nextDir);
    onSort?.(key, nextDir);
  };

  const allSelected = sortedRows.length > 0 && selected.size === sortedRows.length;
  const toggleAll = () => {
    setSelected(allSelected ? new Set() : new Set(sortedRows.map((_, index) => index)));
  };
  const toggleRow = (index: number) => {
    setSelected((prev) => {
      const next = new Set(prev);
      next.has(index) ? next.delete(index) : next.add(index);
      return next;
    });
  };

  return (
    <div className={`relative ${className}`}>
      <div className="overflow-x-auto rounded-2xl border border-[var(--line)] bg-[var(--surface)] mc-glass shadow-[var(--shadow)]">
        <table className="w-full text-xs">
          <thead className="border-b border-[var(--line)] bg-[var(--surface-2)]/60">
            <tr>
              {selectable && (
                <th className="w-10 px-3 py-2.5">
                  <input
                    type="checkbox"
                    checked={allSelected}
                    onChange={toggleAll}
                    aria-label="全选"
                    className="h-3.5 w-3.5 rounded border-[var(--line-2)] accent-[var(--accent)]"
                  />
                </th>
              )}
              {columns.map((column) => (
                <th
                  key={column.key}
                  style={column.width ? { width: column.width } : undefined}
                  className={`px-3 py-2.5 font-medium text-[var(--ink-3)] ${alignClass(column.align)}`}
                >
                  <button
                    type="button"
                    onClick={() => toggleSort(column.key)}
                    className="inline-flex items-center gap-1 transition-colors hover:text-[var(--ink)]"
                  >
                    {column.label}
                    <span className="text-[var(--ink-3)]">
                      <UiIcon
                        name={sortKey === column.key ? (sortDir === "asc" ? "arrow-up" : "arrow-down") : "chevron-down"}
                        size={11}
                      />
                    </span>
                  </button>
                </th>
              ))}
              {actions.length > 0 && <th className="w-20 px-3 py-2.5" />}
            </tr>
          </thead>
          <tbody className="divide-y divide-[var(--line)]">
            {sortedRows.length === 0 && (
              <tr>
                <td
                  colSpan={columns.length + (selectable ? 1 : 0) + (actions.length ? 1 : 0)}
                  className="px-3 py-10 text-center text-[var(--ink-3)]"
                >
                  {emptyText}
                </td>
              </tr>
            )}
            {sortedRows.map((row, index) => {
              const originalIndex = rows.indexOf(row);
              return (
              <tr
                key={index}
                tabIndex={onRowClick ? 0 : undefined}
                onClick={onRowClick ? () => onRowClick(row, originalIndex) : undefined}
                onKeyDown={
                  onRowClick
                    ? (event) => {
                        if (event.target === event.currentTarget && (event.key === "Enter" || event.key === " ")) {
                          event.preventDefault();
                          onRowClick(row, originalIndex);
                        }
                      }
                    : undefined
                }
                className={`group transition-colors hover:bg-[var(--surface-2)]/45 ${
                  onRowClick ? "cursor-pointer focus-visible:bg-[var(--surface-2)]/45 focus-visible:outline-none" : ""
                }`}
              >
                {selectable && (
                  <td className="px-3 py-2.5" onClick={(e) => e.stopPropagation()}>
                    <input
                      type="checkbox"
                      checked={selected.has(index)}
                      onChange={() => toggleRow(index)}
                      aria-label={`选择第 ${index + 1} 行`}
                      className="h-3.5 w-3.5 rounded border-[var(--line-2)] accent-[var(--accent)]"
                    />
                  </td>
                )}
                {columns.map((column) => {
                  const display = edits[originalIndex]?.[column.key] ?? String(row[column.key] ?? "—");
                  const editingThis =
                    isEditable(column.key) &&
                    editing &&
                    editing.rowIndex === originalIndex &&
                    editing.key === column.key;
                  return (
                    <td
                      key={column.key}
                      className={`px-3 py-2.5 text-[var(--ink)] ${alignClass(column.align)} ${
                        column.align === "right" ? "tabular" : ""
                      }`}
                    >
                      {editingThis ? (
                        <input
                          type="text"
                          data-cell-input={column.key}
                          value={editing.draft}
                          aria-label={`编辑 ${column.label}`}
                          onChange={(event) =>
                            setEditing({ rowIndex: originalIndex, key: column.key, draft: event.target.value })
                          }
                          onKeyDown={(event) => {
                            if (event.key === "Enter") commitEdit();
                            else if (event.key === "Escape") cancelEdit();
                          }}
                          onBlur={commitEdit}
                          autoFocus
                          className="w-full min-w-24 rounded-md border border-[var(--accent)] bg-[var(--paper)] px-2 py-0.5 text-xs text-[var(--ink)] outline-none ring-2 ring-[var(--accent)]/25"
                        />
                      ) : isEditable(column.key) ? (
                        <button
                          type="button"
                          data-cell-editable={column.key}
                          title="点击编辑"
                          onClick={(e) => {
                            e.stopPropagation();
                            startEdit(originalIndex, column.key, display);
                          }}
                          className="-mx-1 rounded px-1 py-0.5 text-left underline decoration-dotted decoration-[var(--line-2)] underline-offset-4 hover:bg-[var(--surface-2)]"
                        >
                          {display}
                        </button>
                      ) : (
                        display
                      )}
                    </td>
                  );
                })}
                {actions.length > 0 && (
                  <td className="px-3 py-2.5" onClick={(e) => e.stopPropagation()}>
                    <div className="flex items-center justify-end gap-1 opacity-100 transition-opacity sm:opacity-75 sm:group-hover:opacity-100 sm:group-focus-within:opacity-100">
                      {actions.map((action) => (
                        <button
                          key={action.label}
                          type="button"
                          onClick={(e) => {
                            e.stopPropagation();
                            action.onClick(row);
                          }}
                          aria-label={action.label}
                          title={action.label}
                          className="rounded p-1.5 text-[var(--ink-2)] transition-colors hover:bg-[var(--surface-2)] hover:text-[var(--ink)] sm:p-1"
                        >
                          <UiIcon name={action.icon || "more-horizontal"} size={14} />
                        </button>
                      ))}
                    </div>
                  </td>
                )}
              </tr>
              );
            })}
          </tbody>
        </table>
      </div>

      {selectable && selected.size > 0 && (
        <div className="fixed bottom-6 left-1/2 z-20 flex -translate-x-1/2 items-center gap-3 rounded-full border border-[var(--line-2)] bg-[var(--surface)] px-4 py-2 shadow-[var(--shadow-lift)]">
          <span className="tabular text-xs font-medium text-[var(--ink)]">已选 {selected.size} 项</span>
          <div className="flex items-center gap-1">
            {actions.map((action) => (
              <button
                key={action.label}
                type="button"
                onClick={() => {
                  selected.forEach((index) => action.onClick(sortedRows[index]));
                  setSelected(new Set());
                }}
                className="rounded-full px-2.5 py-1 text-xs text-[var(--ink-2)] transition-colors hover:bg-[var(--surface-2)] hover:text-[var(--ink)]"
              >
                {action.label}
              </button>
            ))}
          </div>
          <button
            type="button"
            onClick={() => setSelected(new Set())}
            aria-label="清除选择"
            className="rounded-full p-1 text-[var(--ink-3)] hover:bg-[var(--surface-2)] hover:text-[var(--ink)]"
          >
            <UiIcon name="x" size={13} />
          </button>
        </div>
      )}
    </div>
  );
};

export default DataTable;
