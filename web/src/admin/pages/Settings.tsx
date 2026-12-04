import { useState } from "react";
import { usePageTitle } from "../../pages/usePageTitle";
import { AdminApiError } from "../api";
import { useLoad, useSettingsSource } from "../source";
import { EditError } from "../store";
import { EditButton, Panel } from "../ui";

export function Settings() {
  usePageTitle("Settings · Admin");
  const source = useSettingsSource();
  const loaded = useLoad(() => source.get(), [source]);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [done, setDone] = useState<string | null>(null);

  const toggle = async (enabled: boolean) => {
    if (!enabled && !window.confirm("Switch the bot off? Visitors get the contact details instead of answers.")) return;
    setBusy(true);
    setError(null);
    setDone(null);
    try {
      await source.setBotEnabled(enabled);
      setDone(enabled ? "The bot is answering again." : "The bot is off: visitors get the contact details.");
      loaded.reload();
    } catch (e) {
      if (e instanceof EditError || e instanceof AdminApiError) setError(e.message);
      else throw e;
    } finally {
      setBusy(false);
    }
  };

  if (loaded.error) {
    return (
      <p className="form-error" role="alert">
        {loaded.error}{" "}
        <button type="button" className="link-button" onClick={loaded.reload}>
          Try again
        </button>
      </p>
    );
  }
  const settings = loaded.data;
  return (
    <>
      <h1 className="admin__title">Settings</h1>
      {!settings ? (
        <p className="muted" role="status">
          Loading…
        </p>
      ) : (
        <>
          <Panel title="Chat bot">
            <p>
              The bot is{" "}
              <span className={`pill ${settings.bot_enabled ? "pill--ok" : "pill--warn"}`}>
                {settings.bot_enabled ? "On" : "Off"}
              </span>
            </p>
            <p className="muted small">
              Off, the chat widget still opens, but every question gets the fallback with your contact
              details and no AI provider is called. Questions are still logged, but don't go to the
              review queue. Use it if answers look wrong or the providers are down.
            </p>
            <div className="actions">
              <EditButton
                className={settings.bot_enabled ? "button button--ghost" : "button button--primary"}
                disabled={busy}
                onClick={() => void toggle(!settings.bot_enabled)}
              >
                {settings.bot_enabled ? "Switch the bot off" : "Switch the bot on"}
              </EditButton>
            </div>
            {error && (
              <p className="form-error" role="alert">
                {error}
              </p>
            )}
            {done && (
              <p className="form-done" role="status">
                {done}
              </p>
            )}
          </Panel>
          <Panel title="Server configuration">
            <p className="muted small">
              Read-only: these are environment variables on the server (docs/setup.md). Secrets are
              never shown.
            </p>
            <div className="table-wrap">
              <table className="admin-table">
                <tbody>
                  {Object.entries(settings.config).map(([name, value]) => (
                    <tr key={name}>
                      <th scope="row">
                        <code>{name}</code>
                      </th>
                      <td>{String(value) || "—"}</td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
          </Panel>
        </>
      )}
    </>
  );
}
