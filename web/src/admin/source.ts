/**
 * Where the admin pages get their data: the API when signed in, or signed out when the API
 * allows public reads (`api`, ADR-0011); otherwise the sample data (view-only demo, ADR-0010).
 * Both have the same shape, so the pages don't care which one they use.
 */
import { useCallback, useEffect, useMemo, useState } from "react";
import { business } from "../content/business";
import { treks } from "../content/treks";
import { fillTemplate, isStale } from "./liveData";
import {
  AdminApiError,
  adminFetch,
  adminFetchText,
  type ImportOut,
  type LiveDatasetOut,
  type LiveHistoryOut,
  type LiveRowOut,
  type SheetPreviewOut,
  type SyncOut,
  type SyncRunOut,
  groupFromApi,
  type ApproveOut,
  type DocumentOut,
  type RetireDocumentOut,
  type UploadOut,
  type VerifiedDetailOut,
  type VerifiedOut,
  type GroupOut,
  type QueueItemOut,
  type RecheckItemOut,
  type ReviewPage,
} from "./api";
import {
  demoEvalDetail,
  demoEvalRuns,
  demoInsights,
  type InsightsOut,
  demoLiveReport,
  type EvalRunDetail,
  type EvalRunPage,
  type LiveQuery,
  type LiveReportOut,
  liveQueryString,
} from "./reports";
import { useAdminSession } from "./session";
import { current, EditError, recheckReason, reviewList, useAdminStore } from "./store";
import type {
  LiveChange,
  LiveDataset,
  LiveRow,
  QuestionGroup,
  ReviewList,
  VerifiedAnswer,
  VerifiedStatus,
  VerifiedVersion,
} from "./types";

export interface QueueRow {
  id: string;
  canonical_question: string;
  topic: string | null;
  ask_count: number;
  last_asked: string;
  latest_confidence: number | null;
  fallback_reason: string | null;
  flags: string[];
}

export interface RecheckRow {
  verified_answer_id: string;
  question: string;
  version: number;
  reason: string;
}

export interface ListPage {
  groups: QueueRow[];
  recheck: RecheckRow[];
  total: number;
  pageSize: number;
}

export interface Approved {
  template: string;
  converted: { literal: string; placeholder: string }[];
}

export interface ReviewSource {
  live: boolean;
  list: (list: ReviewList, page: number) => Promise<ListPage>;
  counts: () => Promise<Record<ReviewList, number>>;
  group: (id: string) => Promise<QuestionGroup | null>;
  /** `template` null = approve the draft as it is (live values converted by the API). */
  approve: (id: string, template: string | null, reviewBy: string | null) => Promise<Approved>;
  outOfScope: (id: string, note: string | null) => Promise<void>;
  docsMissing: (id: string, note: string) => Promise<void>;
  setTopic: (id: string, topic: string | null) => Promise<void>;
}

const LISTS: ReviewList[] = ["unanswered", "thumbs_down", "recheck"];
const DEMO_PAGE = 1000;

export function useReviewSource(): ReviewSource {
  const { token, api, signOut } = useAdminSession();
  const { state, edits } = useAdminStore();

  const call = useCallback(
    async <T,>(path: string, init?: RequestInit): Promise<T> => {
      try {
        return await adminFetch<T>(token, path, init);
      } catch (e) {
        if (e instanceof AdminApiError && e.status === 401) signOut();
        throw e;
      }
    },
    [token, api, signOut],
  );

  return useMemo<ReviewSource>(() => {
    if (api) {
      const page = (list: ReviewList, n: number) =>
        call<ReviewPage<QueueItemOut | RecheckItemOut>>(`/admin/review?list=${list}&page=${n}`);
      return {
        live: true,
        list: async (list, n) => {
          const p = await page(list, n);
          return list === "recheck"
            ? { groups: [], recheck: p.items as RecheckItemOut[], total: p.total, pageSize: p.page_size }
            : { groups: p.items as QueueItemOut[], recheck: [], total: p.total, pageSize: p.page_size };
        },
        counts: async () => {
          const pages = await Promise.all(LISTS.map((l) => page(l, 1)));
          return Object.fromEntries(LISTS.map((l, i) => [l, pages[i]!.total])) as Record<ReviewList, number>;
        },
        group: async (id) => {
          try {
            return groupFromApi(await call<GroupOut>(`/admin/groups/${id}`));
          } catch (e) {
            if (e instanceof AdminApiError && (e.status === 404 || e.status === 422)) return null;
            throw e;
          }
        },
        approve: async (id, template, reviewBy) => {
          const body = { ...(template === null ? {} : { answer_template: template }), review_by: reviewBy };
          const out = await call<ApproveOut>(`/admin/groups/${id}/approve`, {
            method: "POST",
            body: JSON.stringify(body),
          });
          return { template: out.answer_template, converted: out.converted };
        },
        outOfScope: async (id, note) => {
          await call(`/admin/groups/${id}/out-of-scope`, { method: "POST", body: JSON.stringify({ note }) });
        },
        docsMissing: async (id, note) => {
          await call(`/admin/groups/${id}/docs-missing`, { method: "POST", body: JSON.stringify({ note }) });
        },
        setTopic: async (id, topic) => {
          await call(`/admin/groups/${id}`, { method: "PATCH", body: JSON.stringify({ topic: topic ?? "" }) });
        },
      };
    }

    const recheck = (): RecheckRow[] =>
      state.verified
        .filter((a) => recheckReason(a, state) !== null)
        .map((a) => ({
          verified_answer_id: a.id,
          question: current(a).question,
          version: current(a).version,
          reason: recheckReason(a, state)!,
        }));
    return {
      live: false,
      list: async (list) => {
        if (list === "recheck") {
          const rows = recheck();
          return { groups: [], recheck: rows, total: rows.length, pageSize: DEMO_PAGE };
        }
        const groups = reviewList(state, list);
        return { groups, recheck: [], total: groups.length, pageSize: DEMO_PAGE };
      },
      counts: async () => ({
        unanswered: reviewList(state, "unanswered").length,
        thumbs_down: reviewList(state, "thumbs_down").length,
        recheck: recheck().length,
      }),
      group: async (id) => state.groups.find((g) => g.id === id) ?? null,
      approve: async (id, template, reviewBy) => {
        const group = state.groups.find((g) => g.id === id);
        const text = template ?? (group?.latest_answer ?? "").replace(/\s*\[[DVL]\d+\]/g, "");
        edits.approve(id, text, reviewBy);
        return { template: text, converted: [] };
      },
      outOfScope: async (id, note) => edits.outOfScope(id, note),
      docsMissing: async (id, note) => edits.docsMissing(id, note),
      setTopic: async (id, topic) => edits.setTopic(id, topic),
    };
  }, [api, call, state, edits]);
}

/** Loads `load()` and again whenever `deps` change or `reload()` is called. */
export function useLoad<T>(load: () => Promise<T>, deps: unknown[]) {
  const [result, setResult] = useState<{ data: T | null; error: string | null; loading: boolean }>({
    data: null,
    error: null,
    loading: true,
  });
  const [tick, setTick] = useState(0);
  useEffect(() => {
    let cancelled = false;
    setResult((r) => ({ ...r, loading: true, error: null }));
    load().then(
      (data) => !cancelled && setResult({ data, error: null, loading: false }),
      (e: unknown) =>
        !cancelled &&
        setResult({ data: null, error: e instanceof Error ? e.message : "Something went wrong.", loading: false }),
    );
    return () => {
      cancelled = true;
    };
  }, [...deps, tick]);
  return { ...result, reload: () => setTick((t) => t + 1) };
}

// --- Verified answers (#23) ---------------------------------------------------------------------

export interface VerifiedRow {
  id: string;
  question: string;
  status: VerifiedStatus;
  version: number;
  review_by: string | null;
  recheck: boolean;
}

export interface VerifiedView {
  answer: VerifiedAnswer; // versions oldest first; the last one is current
  preview: { text: string; unresolved: string[] };
  recheck: string | null; // why it needs a re-check
}

export interface VerifiedSource {
  live: boolean;
  list: (status: VerifiedStatus | "all") => Promise<VerifiedRow[]>;
  detail: (id: string) => Promise<VerifiedView | null>;
  /** Saves a new version; resolves to the id to show next (a new version has a new id). */
  edit: (id: string, template: string, reviewBy: string | null) => Promise<string>;
  retire: (id: string) => Promise<void>;
  rechecked: (id: string) => Promise<void>;
}

const version = (v: VerifiedOut): VerifiedVersion => ({
  version: v.version,
  question: v.question,
  answer_template: v.answer_template,
  status: v.status,
  needs_recheck: v.needs_recheck ? (v.recheck_reason ?? "needs re-check") : null,
  created_at: v.approved_at,
  review_by: v.review_by,
});

function liveRecheck(v: VerifiedOut, unresolved: string[], today: string): string | null {
  if (v.status !== "active") return null;
  if (v.needs_recheck) return v.recheck_reason ?? "needs re-check";
  if (unresolved.length) return `missing_live_field: ${unresolved.join(", ")}`;
  if (v.review_by && v.review_by < today) return `review date ${v.review_by} passed`;
  return null;
}

export function useVerifiedSource(): VerifiedSource {
  const { token, api, signOut } = useAdminSession();
  const { state, edits } = useAdminStore();

  return useMemo<VerifiedSource>(() => {
    if (api) {
      const call = async <T,>(path: string, init?: RequestInit): Promise<T> => {
        try {
          return await adminFetch<T>(token, path, init);
        } catch (e) {
          if (e instanceof AdminApiError && e.status === 401) signOut();
          throw e;
        }
      };
      const today = new Date().toISOString().slice(0, 10);
      return {
        live: true,
        list: async (status) => {
          const page = await call<{ items: VerifiedOut[] }>(`/admin/verified?status=${status}`);
          return page.items.map((v) => ({
            id: v.id,
            question: v.question,
            status: v.status,
            version: v.version,
            review_by: v.review_by,
            recheck: liveRecheck(v, [], today) !== null,
          }));
        },
        detail: async (id) => {
          try {
            const d = await call<VerifiedDetailOut>(`/admin/verified/${id}/history`);
            return {
              answer: { id: d.current.id, group_id: d.current.group_id, versions: d.versions.map(version) },
              preview: d.preview,
              recheck: liveRecheck(d.current, d.preview.unresolved, today),
            };
          } catch (e) {
            if (e instanceof AdminApiError && (e.status === 404 || e.status === 422)) return null;
            throw e;
          }
        },
        edit: async (id, template, reviewBy) => {
          const d = await call<VerifiedDetailOut>(`/admin/verified/${id}`, {
            method: "PUT",
            body: JSON.stringify({ answer_template: template, review_by: reviewBy }),
          });
          return d.current.id;
        },
        retire: async (id) => {
          await call(`/admin/verified/${id}/retire`, { method: "POST" });
        },
        rechecked: async (id) => {
          await call(`/admin/verified/${id}/rechecked`, { method: "POST", body: "{}" });
        },
      };
    }

    return {
      live: false,
      list: async (status) =>
        state.verified
          .filter((a) => status === "all" || current(a).status === status)
          .map((a) => ({
            id: a.id,
            question: current(a).question,
            status: current(a).status,
            version: current(a).version,
            review_by: current(a).review_by,
            recheck: recheckReason(a, state) !== null,
          })),
      detail: async (id) => {
        const answer = state.verified.find((a) => a.id === id);
        if (!answer) return null;
        const filled = fillTemplate(current(answer).answer_template, state.datasets);
        return {
          answer,
          preview: { text: filled.text, unresolved: filled.missing },
          recheck: recheckReason(answer, state),
        };
      },
      edit: async (id, template, reviewBy) => {
        edits.editVerified(id, template, reviewBy);
        return id;
      },
      retire: async (id) => edits.retire(id),
      rechecked: async (id) => edits.rechecked(id),
    };
  }, [token, api, signOut, state, edits]);
}

// --- Documents (#24) ----------------------------------------------------------------------------

export interface DocumentRow {
  id: string;
  slug: string;
  title: string;
  version: number;
  status: "active" | "superseded" | "retired";
  effective_date: string;
  valid_until: string | null;
  expired: boolean;
  /** Search chunks (live) or headed sections (demo, read from the sample files). */
  parts: number;
}

export interface UploadFields {
  file: File;
  slug: string;
  title: string;
  effective_date: string;
  valid_until: string;
}

export interface Uploaded {
  outcome: UploadOut["outcome"];
  version: number;
  chunks: number;
  rechecked: number;
  title: string;
}

export interface DocumentsSource {
  live: boolean;
  list: () => Promise<DocumentRow[]>;
  /** Blank fields are left out, so Markdown front matter is used. */
  upload: (fields: UploadFields) => Promise<Uploaded>;
  /** Resolves to how many verified answers were flagged for re-check. */
  retire: (id: string) => Promise<number>;
}

const documentRow = (d: DocumentOut): DocumentRow => ({
  id: d.id,
  slug: d.slug,
  title: d.title,
  version: d.version,
  status: d.status,
  effective_date: d.effective_date,
  valid_until: d.valid_until,
  expired: d.expired,
  parts: d.chunks,
});

export function useDocumentsSource(): DocumentsSource {
  const { token, api, signOut } = useAdminSession();
  const { state } = useAdminStore();

  return useMemo<DocumentsSource>(() => {
    if (api) {
      const call = async <T,>(path: string, init?: RequestInit): Promise<T> => {
        try {
          return await adminFetch<T>(token, path, init);
        } catch (e) {
          if (e instanceof AdminApiError && e.status === 401) signOut();
          throw e;
        }
      };
      return {
        live: true,
        list: async () => (await call<{ items: DocumentOut[] }>("/admin/documents")).items.map(documentRow),
        upload: async ({ file, ...fields }) => {
          const form = new FormData();
          form.append("file", file);
          for (const [name, value] of Object.entries(fields)) {
            if (value.trim()) form.append(name, value.trim());
          }
          const out = await call<UploadOut>("/admin/documents", { method: "POST", body: form });
          return {
            outcome: out.outcome,
            version: out.version,
            chunks: out.chunks,
            rechecked: out.rechecked,
            title: out.document.title,
          };
        },
        retire: async (id) =>
          (await call<RetireDocumentOut>(`/admin/documents/${id}/retire`, { method: "POST" })).rechecked,
      };
    }

    const today = state.now.slice(0, 10);
    const viewOnly = () => Promise.reject(new EditError("View-only demo: sign in to change documents."));
    return {
      live: false,
      list: async () =>
        state.documents.map((d) => ({
          id: d.slug,
          slug: d.slug,
          title: d.title,
          version: d.version,
          status: "active",
          effective_date: d.effective_date,
          valid_until: d.valid_until,
          expired: d.valid_until !== null && d.valid_until < today,
          parts: d.sections,
        })),
      upload: viewOnly,
      retire: viewOnly,
    };
  }, [token, api, signOut, state]);
}

// --- Live data (#25) ----------------------------------------------------------------------------

export interface DatasetSummary {
  name: string;
  title: string;
  description: string;
  source: "manual" | "sheet";
  rows: number;
  updated_at: string; // as of: last change, or last sync for a sheet
  stale: boolean;
}

export interface SheetInfo {
  sheet_url: string;
  sheet_range: string;
  column_map: Record<string, string>; // sheet column -> data set column
}

export interface DatasetView {
  dataset: LiveDataset; // rows and history as text, like the admin table
  stale: boolean;
  sheet: SheetInfo | null;
  lastSync: { at: string | null; status: string | null };
  serviceAccount: string | null; // share sheets with this address to link them
}

export type SheetPreview = SheetPreviewOut;
export type SyncResult = SyncOut;
export type SyncRun = SyncRunOut;

export interface ImportResult {
  applied: boolean;
  counts: { added: number; changed: number; unchanged: number };
  rows: { line: number; key: string; change: "added" | "changed" | "unchanged" }[];
  problems: { line: number; column: string | null; message: string }[];
}

export interface LiveSource {
  live: boolean;
  list: () => Promise<DatasetSummary[]>;
  dataset: (name: string) => Promise<DatasetView | null>;
  /** `originalKey` null = a new row. */
  putRow: (dataset: LiveDataset, row: LiveRow, originalKey: string | null) => Promise<void>;
  deleteRow: (name: string, key: string) => Promise<void>;
  importCsv: (name: string, file: File, dryRun: boolean) => Promise<ImportResult>;
  exportCsv: (name: string) => Promise<string>;
  /** Read and validate the sheet without writing; `columnMap` null = match column names. */
  testSheet: (name: string, url: string, range: string, columnMap: Record<string, string> | null) => Promise<SheetPreview>;
  linkSheet: (name: string, url: string, range: string, columnMap: Record<string, string>) => Promise<SyncResult>;
  syncNow: (name: string) => Promise<SyncResult>;
  unlinkSheet: (name: string) => Promise<void>;
  syncLog: (name: string) => Promise<SyncRun[]>;
}

/** An error about one field of a row (the API's 422 `column`). */
export class RowFieldError extends Error {
  constructor(
    readonly column: string | null,
    message: string,
  ) {
    super(message);
  }
}

const text = (values: Record<string, string | number> | null): LiveRow | null =>
  values === null ? null : Object.fromEntries(Object.entries(values).map(([k, v]) => [k, String(v)]));

function csvCell(value: string): string {
  return /[",\n\r]/.test(value) ? `"${value.replace(/"/g, '""')}"` : value;
}

/** The same columns the API exports and imports: the key field, then the fields. */
export function datasetCsv(dataset: LiveDataset): string {
  const columns = [dataset.key_field, ...dataset.fields.map((f) => f.name)];
  return [columns, ...dataset.rows.map((r) => columns.map((c) => r[c] ?? ""))]
    .map((cells) => cells.map(csvCell).join(","))
    .join("\n")
    .concat("\n");
}

export function useLiveSource(): LiveSource {
  const { token, api, signOut } = useAdminSession();
  const { state, edits } = useAdminStore();

  return useMemo<LiveSource>(() => {
    if (api) {
      const call = async <T,>(path: string, init?: RequestInit): Promise<T> => {
        try {
          return await adminFetch<T>(token, path, init);
        } catch (e) {
          if (e instanceof AdminApiError && e.status === 401) signOut();
          throw e;
        }
      };
      const summary = (d: LiveDatasetOut): DatasetSummary => ({
        name: d.name,
        title: d.title,
        description: d.description ?? "",
        source: d.source,
        rows: d.rows,
        updated_at: d.data_as_of,
        stale: d.stale,
      });
      return {
        live: true,
        list: async () => (await call<{ items: LiveDatasetOut[] }>("/admin/live")).items.map(summary),
        dataset: async (name) => {
          try {
            const [rows, history, sets] = await Promise.all([
              call<{ dataset: LiveDatasetOut; items: LiveRowOut[] }>(`/admin/live/${name}/rows`),
              call<{ items: LiveHistoryOut[] }>(`/admin/live/${name}/history`),
              call<{ service_account_email: string | null }>("/admin/live"),
            ]);
            const d = rows.dataset;
            const changes: LiveChange[] = history.items.map((h) => ({
              at: h.changed_at,
              key: h.key,
              action: h.new_values === null ? "delete" : "upsert",
              before: text(h.old_values),
              after: text(h.new_values),
            }));
            return {
              stale: d.stale,
              sheet: d.sheet,
              lastSync: { at: d.last_synced_at, status: d.last_sync_status },
              serviceAccount: sets.service_account_email,
              dataset: {
                name: d.name,
                title: d.title,
                description: d.description ?? "",
                key_field: d.key_field,
                fields: d.fields.map((f) => ({ ...f, unit: f.unit ?? undefined })),
                source: d.source,
                updated_at: d.data_as_of,
                rows: rows.items.map((r) => ({ ...text(r.values), [d.key_field]: r.key })),
                history: changes,
              },
            };
          } catch (e) {
            if (e instanceof AdminApiError && e.status === 404) return null;
            throw e;
          }
        },
        putRow: async (dataset, row, originalKey) => {
          const keyField = dataset.key_field;
          const key = (row[keyField] ?? "").trim();
          if (originalKey === null && dataset.rows.some((r) => r[keyField] === key)) {
            throw new RowFieldError(keyField, `A row with key ${key} already exists.`);
          }
          try {
            await call(`/admin/live/${dataset.name}/rows/${encodeURIComponent(key)}`, {
              method: "PUT",
              body: JSON.stringify({ values: row }),
            });
          } catch (e) {
            if (e instanceof AdminApiError && e.status === 422) {
              const column = (e.body as { column?: string } | null)?.column ?? null;
              throw new RowFieldError(column, e.message);
            }
            throw e;
          }
        },
        deleteRow: async (name, key) => {
          await call(`/admin/live/${name}/rows/${encodeURIComponent(key)}`, { method: "DELETE" });
        },
        importCsv: async (name, file, dryRun) => {
          const form = new FormData();
          form.append("file", file);
          try {
            return await call<ImportOut>(`/admin/live/${name}/import?dry_run=${dryRun}`, { method: "POST", body: form });
          } catch (e) {
            // Problems found when applying: nothing was written, and the body says why.
            if (e instanceof AdminApiError && e.status === 422 && (e.body as ImportOut | null)?.problems) {
              return e.body as ImportOut;
            }
            throw e;
          }
        },
        exportCsv: async (name) => {
          try {
            return await adminFetchText(token, `/admin/live/${name}/export`);
          } catch (e) {
            if (e instanceof AdminApiError && e.status === 401) signOut();
            throw e;
          }
        },
        testSheet: (name, url, range, columnMap) =>
          call<SheetPreviewOut>(`/admin/live/${name}/sheet?dry_run=true`, {
            method: "POST",
            body: JSON.stringify({ sheet_url: url, sheet_range: range, column_map: columnMap }),
          }),
        linkSheet: async (name, url, range, columnMap) =>
          (
            await call<{ sync: SyncOut }>(`/admin/live/${name}/sheet`, {
              method: "POST",
              body: JSON.stringify({ sheet_url: url, sheet_range: range, column_map: columnMap }),
            })
          ).sync,
        syncNow: (name) => call<SyncOut>(`/admin/live/${name}/sheet/sync`, { method: "POST" }),
        unlinkSheet: async (name) => {
          await call(`/admin/live/${name}/sheet`, { method: "DELETE" });
        },
        syncLog: async (name) => (await call<{ items: SyncRunOut[] }>(`/admin/live/${name}/sync-log`)).items,
      };
    }

    const viewOnly = () => Promise.reject(new EditError("View-only demo: sign in to change live data."));
    const find = (name: string) => state.datasets.find((d) => d.name === name) ?? null;
    return {
      live: false,
      list: async () =>
        state.datasets.map((d) => ({
          name: d.name,
          title: d.title,
          description: d.description,
          source: d.source,
          rows: d.rows.length,
          updated_at: d.updated_at,
          stale: isStale(d, state.now),
        })),
      dataset: async (name) => {
        const d = find(name);
        if (!d) return null;
        const linked = d.source === "sheet";
        return {
          dataset: d,
          stale: isStale(d, state.now),
          // The demo's sheet-linked data set comes from the seed files; the link is illustrative.
          sheet: linked
            ? {
                sheet_url: "https://docs.google.com/spreadsheets/",
                sheet_range: `${d.title}!A1:F100`,
                column_map: Object.fromEntries([d.key_field, ...d.fields.map((f) => f.name)].map((c) => [c, c])),
              }
            : null,
          lastSync: { at: linked ? d.updated_at : null, status: linked ? "ok" : null },
          serviceAccount: null,
        };
      },
      putRow: async (dataset, row, originalKey) => edits.upsertRow(dataset.name, row, originalKey),
      deleteRow: async (name, key) => edits.deleteRow(name, key),
      importCsv: viewOnly,
      testSheet: viewOnly,
      linkSheet: viewOnly,
      syncNow: viewOnly,
      unlinkSheet: viewOnly,
      syncLog: async (name) => {
        const d = find(name);
        if (!d || d.source !== "sheet") return [];
        return [
          { id: 1, started_at: d.updated_at, finished_at: d.updated_at, status: "ok", added: 0, changed: 0, removed: 0, errors: [] },
        ];
      },
      exportCsv: async (name) => {
        const d = find(name);
        if (!d) throw new EditError(`Unknown data set ${name}.`);
        return datasetCsv(d);
      },
    };
  }, [token, api, signOut, state, edits]);
}

// --- Settings (#27) -----------------------------------------------------------------------------

export interface SettingsView {
  bot_enabled: boolean;
  config: Record<string, number | string>; // read-only, set as environment variables
}

export interface SettingsSource {
  live: boolean;
  get: () => Promise<SettingsView>;
  setBotEnabled: (enabled: boolean) => Promise<SettingsView>;
}

/** The documented defaults (docs/answer-pipeline.md, docs/live-data.md), shown in the demo. */
const DEMO_SETTINGS: SettingsView = {
  bot_enabled: true,
  config: {
    LLM_PROVIDER: "groq",
    LLM_MODEL: "openai/gpt-oss-120b",
    EMBEDDING_MODEL: "gemini-embedding-001",
    MAX_QUESTIONS_PER_SESSION_PER_DAY: 30,
    MAX_QUESTIONS_PER_IP_PER_DAY: 100,
    LIVE_DATA_STALE_DAYS: 14,
    LOG_RETENTION_DAYS: 90,
    MAX_UPLOAD_MB: 10,
  },
};

export function useSettingsSource(): SettingsSource {
  const { token, api, signOut } = useAdminSession();
  return useMemo<SettingsSource>(() => {
    if (api) {
      const call = async <T,>(path: string, init?: RequestInit): Promise<T> => {
        try {
          return await adminFetch<T>(token, path, init);
        } catch (e) {
          if (e instanceof AdminApiError && e.status === 401) signOut();
          throw e;
        }
      };
      return {
        live: true,
        get: () => call<SettingsView>("/admin/settings"),
        setBotEnabled: (enabled) =>
          call<SettingsView>("/admin/settings", { method: "PUT", body: JSON.stringify({ bot_enabled: enabled }) }),
      };
    }
    return {
      live: false,
      get: async () => DEMO_SETTINGS,
      setBotEnabled: () => Promise.reject(new EditError("View-only demo: sign in to change settings.")),
    };
  }, [token, api, signOut]);
}

// --- Reports (#30) ------------------------------------------------------------------------------

export interface ReportsSource {
  live: boolean;
  liveReport: (query: LiveQuery) => Promise<LiveReportOut>;
  /** The report as a Markdown or CSV file; null in the demo (nothing real to export). */
  exportLive: ((query: LiveQuery, format: "md" | "csv") => Promise<string>) | null;
  evalRuns: (page: number) => Promise<EvalRunPage>;
  evalRun: (id: string) => Promise<EvalRunDetail | null>;
  insights: (days: number) => Promise<InsightsOut>;
}

export function useReportsSource(): ReportsSource {
  const { token, api, signOut } = useAdminSession();
  const { state } = useAdminStore();
  return useMemo<ReportsSource>(() => {
    if (api) {
      const guard = async <T,>(f: () => Promise<T>): Promise<T> => {
        try {
          return await f();
        } catch (e) {
          if (e instanceof AdminApiError && e.status === 401) signOut();
          throw e;
        }
      };
      return {
        live: true,
        liveReport: (query) => guard(() => adminFetch<LiveReportOut>(token, `/admin/reports/live?${liveQueryString(query)}`)),
        exportLive: (query, format) =>
          guard(() => adminFetchText(token, `/admin/reports/live?${liveQueryString(query)}&format=${format}`)),
        evalRuns: (page) => guard(() => adminFetch<EvalRunPage>(token, `/admin/reports/eval?page=${page}`)),
        evalRun: (id) =>
          guard(async () => {
            try {
              return await adminFetch<EvalRunDetail>(token, `/admin/reports/eval/${id}`);
            } catch (e) {
              if (e instanceof AdminApiError && (e.status === 404 || e.status === 422)) return null;
              throw e;
            }
          }),
        insights: (days) => guard(() => adminFetch<InsightsOut>(token, `/admin/insights?days=${days}`)),
      };
    }
    return {
      live: false,
      liveReport: async (query) => demoLiveReport(query, state.now, business.timezone),
      exportLive: null,
      evalRuns: async () => ({ page: 1, page_size: 20, total: demoEvalRuns.length, items: demoEvalRuns }),
      evalRun: async (id) => demoEvalDetail(id),
      insights: async (days) => demoInsights(state.groups, days, state.now, business.timezone),
    };
  }, [token, api, signOut, state.now, state.groups]);
}

// --- All questions (#80) ------------------------------------------------------------------------

export type Outcome = "answered" | "verified" | "clarified" | "fallback" | "error" | "rate_limited";

/** One logged question, as GET /admin/questions returns it. */
export interface QuestionRow {
  id: string;
  asked_at: string;
  guest: string | null;
  question: string;
  outcome: Outcome;
  llm_confidence: number | null;
  confidence: number | null;
  answer: string | null;
  draft: string | null;
  fallback_reason: string | null;
  group_id: string | null;
  feedback: number | null;
}

export interface QuestionQuery {
  outcome: Outcome | null;
  guest: string | null;
  text: string;
  page: number;
}

export interface QuestionPage {
  page: number;
  page_size: number;
  total: number;
  items: QuestionRow[];
}

export interface QuestionsSource {
  live: boolean;
  list: (query: QuestionQuery) => Promise<QuestionPage>;
}

export function questionQueryString(query: QuestionQuery): string {
  const params = new URLSearchParams();
  if (query.outcome) params.set("outcome", query.outcome);
  if (query.guest) params.set("guest", query.guest);
  if (query.text.trim()) params.set("q", query.text.trim());
  params.set("page", String(query.page));
  return params.toString();
}

const SHOWN: Outcome[] = ["answered", "verified", "clarified"];

/** The sample groups' questions as a question log (one fictional guest per group). */
export function demoQuestions(groups: QuestionGroup[]): QuestionRow[] {
  return groups
    .flatMap((g, gi) =>
      g.recent_questions.map((q, qi) => {
        const outcome = q.outcome as Outcome;
        const shown = SHOWN.includes(outcome);
        return {
          id: `${g.id}-${qi}`,
          asked_at: q.asked_at,
          guest: `demo-guest-${(gi % 4) + 1}`,
          question: q.question,
          outcome,
          llm_confidence: q.confidence,
          confidence: q.confidence,
          answer: shown ? g.latest_answer : null,
          draft: shown ? null : g.latest_answer,
          fallback_reason: shown ? null : g.fallback_reason,
          group_id: g.id,
          feedback: null,
        };
      }),
    )
    .sort((a, b) => b.asked_at.localeCompare(a.asked_at));
}

export function useQuestionsSource(): QuestionsSource {
  const { token, api, signOut } = useAdminSession();
  const { state } = useAdminStore();
  return useMemo<QuestionsSource>(() => {
    if (api) {
      return {
        live: true,
        list: async (query) => {
          try {
            return await adminFetch<QuestionPage>(token, `/admin/questions?${questionQueryString(query)}`);
          } catch (e) {
            if (e instanceof AdminApiError && e.status === 401) signOut();
            throw e;
          }
        },
      };
    }
    return {
      live: false,
      list: async (query) => {
        const text = query.text.trim().toLowerCase();
        const rows = demoQuestions(state.groups).filter(
          (r) =>
            (!query.outcome || r.outcome === query.outcome) &&
            (!query.guest || r.guest === query.guest) &&
            (!text || r.question.toLowerCase().includes(text)),
        );
        return { page: 1, page_size: DEMO_PAGE, total: rows.length, items: rows };
      },
    };
  }, [token, api, signOut, state.groups]);
}

// --- Website crawler (#86) ----------------------------------------------------------------------

export interface CrawledPageOut {
  url: string;
  slug: string;
  title: string;
  outcome: "created" | "updated" | "unchanged";
}

export interface CrawlSummary {
  address: string;
  excluded: string[];
  started_at: string;
  finished_at: string | null;
  pages: CrawledPageOut[];
  skipped: { url: string; reason: string }[];
  retired: string[];
  limit_reached: boolean;
  error: string | null;
}

export interface WebsiteView {
  address: string | null;
  excluded: string[];
  max_pages: number;
  last_crawl: CrawlSummary | null;
}

export interface WebsiteSource {
  live: boolean;
  get: () => Promise<WebsiteView>;
  save: (address: string | null, excluded: string[]) => Promise<WebsiteView>;
  crawl: () => Promise<CrawlSummary>;
}

const DEMO_SITE = "https://yeti-ridge.example";

/** The demo: the fictional site's own pages, read the day before the demo's "now". */
export function demoWebsite(now: string): WebsiteView {
  const finished = new Date(Date.parse(now) - 86_400_000).toISOString();
  const pages: CrawledPageOut[] = [
    { url: `${DEMO_SITE}/`, slug: "web-home", title: "Trek the Himalaya with guides who call it home", outcome: "unchanged" },
    { url: `${DEMO_SITE}/about`, slug: "web-about", title: "About us", outcome: "unchanged" },
    ...treks.map((t) => ({
      url: `${DEMO_SITE}/treks/${t.slug}`,
      slug: `web-treks-${t.slug}`,
      title: t.title,
      outcome: "unchanged" as const,
    })),
  ];
  return {
    address: `${DEMO_SITE}/`,
    excluded: ["/finance", "/account/*"],
    max_pages: 100,
    last_crawl: {
      address: `${DEMO_SITE}/`,
      excluded: ["/finance", "/account/*"],
      started_at: new Date(Date.parse(finished) - 40_000).toISOString(),
      finished_at: finished,
      pages,
      skipped: [
        { url: `${DEMO_SITE}/admin`, reason: "blocked by robots.txt" },
        { url: `${DEMO_SITE}/finance`, reason: "excluded (/finance)" },
      ],
      retired: [],
      limit_reached: false,
      error: null,
    },
  };
}

export function useWebsiteSource(): WebsiteSource {
  const { token, api, signOut } = useAdminSession();
  const { state } = useAdminStore();
  return useMemo<WebsiteSource>(() => {
    if (api) {
      const call = async <T,>(path: string, init?: RequestInit): Promise<T> => {
        try {
          return await adminFetch<T>(token, path, init);
        } catch (e) {
          if (e instanceof AdminApiError && e.status === 401) signOut();
          throw e;
        }
      };
      return {
        live: true,
        get: () => call<WebsiteView>("/admin/website"),
        save: (address, excluded) =>
          call<WebsiteView>("/admin/website", { method: "PUT", body: JSON.stringify({ address, excluded }) }),
        crawl: () => call<CrawlSummary>("/admin/website/crawl", { method: "POST" }),
      };
    }
    const viewOnly = () => Promise.reject(new EditError("View-only demo: sign in to change the website settings."));
    return {
      live: false,
      get: async () => demoWebsite(state.now),
      save: viewOnly,
      crawl: viewOnly,
    };
  }, [token, api, signOut, state.now]);
}
