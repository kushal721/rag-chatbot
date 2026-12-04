/**
 * The admin data shown on every page and the edits on it.
 *
 * Until the admin APIs land (#22-#26) the data is the sample in demo.ts. Signed out, every
 * edit is refused (view-only demo). Signed in, edits apply to this tab's copy so the whole
 * workflow can be tried; they reach the database once each page is connected to its API.
 * The rules follow the API: approval creates verified answer v1, an edit adds a version and
 * supersedes the old one (never overwrites), live values must be placeholders.
 */
import { createContext, useContext, useMemo, useReducer, type ReactNode } from "react";
import { DEMO_NOW, demoDatasets, demoDocuments, demoGroups, demoVerified } from "./demo";
import { fillTemplate, literalLiveValues, rowProblems } from "./liveData";
import { useAdminSession } from "./session";
import type {
  DocumentInfo,
  LiveDataset,
  LiveRow,
  QuestionGroup,
  ReviewList,
  VerifiedAnswer,
  VerifiedVersion,
} from "./types";

export interface AdminState {
  groups: QuestionGroup[];
  verified: VerifiedAnswer[];
  datasets: LiveDataset[];
  documents: DocumentInfo[];
  now: string;
}

export function initialState(): AdminState {
  return {
    groups: structuredClone(demoGroups),
    verified: structuredClone(demoVerified),
    datasets: demoDatasets(),
    documents: demoDocuments,
    now: DEMO_NOW,
  };
}

export class EditError extends Error {}

export const current = (answer: VerifiedAnswer): VerifiedVersion =>
  answer.versions[answer.versions.length - 1]!;

/** Why a verified answer needs a re-check, or null. */
export function recheckReason(answer: VerifiedAnswer, state: AdminState): string | null {
  const v = current(answer);
  if (v.status !== "active") return null;
  if (v.needs_recheck) return v.needs_recheck;
  const { missing } = fillTemplate(v.answer_template, state.datasets);
  if (missing.length) return `missing_live_field: ${missing.join(", ")}`;
  if (v.review_by && v.review_by < state.now.slice(0, 10)) return `review date ${v.review_by} passed`;
  return null;
}

/** FR-10 lists. Unanswered: confidence < 100, most asked first; thumbs down: newest first. */
export function reviewList(state: AdminState, list: ReviewList): QuestionGroup[] {
  const byAsks = (a: QuestionGroup, b: QuestionGroup) =>
    b.ask_count - a.ask_count || b.last_asked.localeCompare(a.last_asked);
  if (list === "unanswered") {
    return state.groups
      .filter((g) => g.review_status === "needs_review" && (g.latest_confidence ?? 0) < 100)
      .sort(byAsks);
  }
  if (list === "thumbs_down") {
    return state.groups
      .filter((g) => g.flags.includes("thumbs_down"))
      .sort((a, b) => b.last_asked.localeCompare(a.last_asked));
  }
  return [];
}

export function templateProblems(template: string): string | null {
  if (!template.trim()) return "The answer is empty.";
  const literals = literalLiveValues(template);
  if (literals.length) {
    return `Write live values as placeholders, not text: ${literals.join(", ")}. For example {trek_prices.price_usd:abc|usd}.`;
  }
  return null;
}

type Action =
  | { type: "approve"; groupId: string; template: string; reviewBy: string | null }
  | { type: "status"; groupId: string; status: "out_of_scope"; note: string | null }
  | { type: "docs_missing"; groupId: string; note: string }
  | { type: "topic"; groupId: string; topic: string | null }
  | { type: "edit_verified"; id: string; template: string; reviewBy: string | null }
  | { type: "retire"; id: string }
  | { type: "rechecked"; id: string }
  | { type: "upsert_row"; dataset: string; row: LiveRow; originalKey: string | null }
  | { type: "delete_row"; dataset: string; key: string };

function updateGroup(state: AdminState, id: string, f: (g: QuestionGroup) => QuestionGroup) {
  return { ...state, groups: state.groups.map((g) => (g.id === id ? f(g) : g)) };
}

function updateVerified(state: AdminState, id: string, f: (a: VerifiedAnswer) => VerifiedAnswer) {
  return { ...state, verified: state.verified.map((a) => (a.id === id ? f(a) : a)) };
}

export function reduce(state: AdminState, action: Action): AdminState {
  switch (action.type) {
    case "approve": {
      const group = state.groups.find((g) => g.id === action.groupId)!;
      const id = `va-${group.id}`;
      const answer: VerifiedAnswer = {
        id,
        group_id: group.id,
        versions: [
          {
            version: 1,
            question: group.canonical_question,
            answer_template: action.template,
            status: "active",
            needs_recheck: null,
            created_at: state.now,
            review_by: action.reviewBy,
          },
        ],
      };
      return {
        ...updateGroup(state, group.id, (g) => ({
          ...g,
          review_status: "approved",
          flags: g.flags.filter((f) => f !== "thumbs_down" && f !== "docs_missing"),
          verified_answer_id: id,
        })),
        verified: [...state.verified, answer],
      };
    }
    case "status":
      return updateGroup(state, action.groupId, (g) => ({
        ...g,
        review_status: action.status,
        admin_note: action.note,
        flags: g.flags.filter((f) => f !== "thumbs_down"),
      }));
    case "docs_missing":
      return updateGroup(state, action.groupId, (g) => ({
        ...g,
        review_status: "needs_review", // stays in the queue until the documents are updated
        admin_note: action.note,
        flags: [...g.flags.filter((f) => f !== "thumbs_down" && f !== "docs_missing"), "docs_missing"],
      }));
    case "topic":
      return updateGroup(state, action.groupId, (g) => ({ ...g, topic: action.topic }));
    case "edit_verified":
      return updateVerified(state, action.id, (a) => {
        const old = current(a);
        return {
          ...a,
          versions: [
            ...a.versions.slice(0, -1),
            { ...old, status: "superseded" },
            {
              ...old,
              version: old.version + 1,
              answer_template: action.template,
              status: "active",
              needs_recheck: null,
              created_at: state.now,
              review_by: action.reviewBy,
            },
          ],
        };
      });
    case "retire": {
      const retired = updateVerified(state, action.id, (a) => ({
        ...a,
        versions: [...a.versions.slice(0, -1), { ...current(a), status: "retired" }],
      }));
      const groupId = state.verified.find((a) => a.id === action.id)?.group_id;
      // The question has no answer any more: back to the review queue.
      return groupId
        ? updateGroup(retired, groupId, (g) =>
            g.review_status === "approved" ? { ...g, review_status: "needs_review" } : g,
          )
        : retired;
    }
    case "rechecked":
      return updateVerified(state, action.id, (a) => ({
        ...a,
        versions: [
          ...a.versions.slice(0, -1),
          { ...current(a), needs_recheck: null, review_by: null },
        ],
      }));
    case "upsert_row":
    case "delete_row":
      return {
        ...state,
        datasets: state.datasets.map((d) => {
          if (d.name !== action.dataset) return d;
          const keyOf = (r: LiveRow) => r[d.key_field] ?? "";
          const findKey = action.type === "delete_row" ? action.key : (action.originalKey ?? keyOf(action.row));
          const before = d.rows.find((r) => keyOf(r) === findKey) ?? null;
          const rows =
            action.type === "delete_row"
              ? d.rows.filter((r) => keyOf(r) !== action.key)
              : before
                ? d.rows.map((r) => (r === before ? action.row : r))
                : [...d.rows, action.row];
          return {
            ...d,
            rows,
            updated_at: state.now,
            history: [
              {
                at: state.now,
                key: action.type === "delete_row" ? action.key : keyOf(action.row),
                action: action.type === "delete_row" ? "delete" : "upsert",
                before,
                after: action.type === "delete_row" ? null : action.row,
              },
              ...d.history,
            ],
          };
        }),
      };
  }
}

/** Topics are trimmed, single-spaced and lower case, like the API stores them; empty = none. */
export function normalTopic(topic: string | null): string | null {
  return (topic ?? "").trim().replace(/\s+/g, " ").toLowerCase() || null;
}

export type Edits = {
  approve: (groupId: string, template: string, reviewBy: string | null) => void;
  outOfScope: (groupId: string, note: string | null) => void;
  docsMissing: (groupId: string, note: string) => void;
  setTopic: (groupId: string, topic: string | null) => void;
  editVerified: (id: string, template: string, reviewBy: string | null) => void;
  retire: (id: string) => void;
  rechecked: (id: string) => void;
  upsertRow: (dataset: string, row: LiveRow, originalKey: string | null) => void;
  deleteRow: (dataset: string, key: string) => void;
};

interface Store {
  state: AdminState;
  canEdit: boolean;
  edits: Edits;
}

const StoreContext = createContext<Store | null>(null);

export function AdminStoreProvider({ children }: { children: ReactNode }) {
  const { signedIn } = useAdminSession();
  const [state, dispatch] = useReducer(reduce, undefined, initialState);
  const { datasets } = state;

  const edits = useMemo<Edits>(() => {
    // The view-only demo can't change anything, whatever the UI shows.
    const run = (action: Action) => {
      if (!signedIn) throw new EditError("Sign in to edit.");
      dispatch(action);
    };
    // Rows of a data set linked to a Google Sheet are edited in the sheet (API: 409).
    const manualDataset = (name: string) => {
      const set = datasets.find((d) => d.name === name);
      if (!set) throw new EditError(`Unknown data set ${name}.`);
      if (set.source === "sheet") throw new EditError("This data set is linked to a Google Sheet: edit the sheet.");
      return set;
    };
    const checkTemplate = (template: string) => {
      const problem = templateProblems(template);
      if (problem) throw new EditError(problem);
    };
    return {
      approve: (groupId, template, reviewBy) => {
        checkTemplate(template);
        run({ type: "approve", groupId, template, reviewBy });
      },
      outOfScope: (groupId, note) => run({ type: "status", groupId, status: "out_of_scope", note }),
      docsMissing: (groupId, note) => {
        if (!note.trim()) throw new EditError("Say what the documents are missing.");
        run({ type: "docs_missing", groupId, note });
      },
      setTopic: (groupId, topic) => run({ type: "topic", groupId, topic: normalTopic(topic) }),
      editVerified: (id, template, reviewBy) => {
        checkTemplate(template);
        run({ type: "edit_verified", id, template, reviewBy });
      },
      retire: (id) => run({ type: "retire", id }),
      rechecked: (id) => run({ type: "rechecked", id }),
      upsertRow: (dataset, row, originalKey) => {
        const set = manualDataset(dataset);
        const key = row[set.key_field] ?? "";
        if (key !== originalKey && set.rows.some((r) => r[set.key_field] === key)) {
          throw new EditError(`A row with key ${key} already exists.`);
        }
        if (Object.keys(rowProblems(set.fields, set.key_field, row)).length) {
          throw new EditError("Fix the highlighted fields.");
        }
        run({ type: "upsert_row", dataset, row, originalKey });
      },
      deleteRow: (dataset, key) => {
        manualDataset(dataset);
        run({ type: "delete_row", dataset, key });
      },
    };
  }, [signedIn, datasets]);

  const value = useMemo(() => ({ state, canEdit: signedIn, edits }), [state, signedIn, edits]);
  return <StoreContext.Provider value={value}>{children}</StoreContext.Provider>;
}

export function useAdminStore(): Store {
  const store = useContext(StoreContext);
  if (!store) throw new Error("useAdminStore outside AdminStoreProvider");
  return store;
}
