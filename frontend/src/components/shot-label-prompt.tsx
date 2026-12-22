"use client";

import { useEffect, useState } from "react";
import { getShotLabel, saveShotLabel, type ShotLabel, type ShotLabelState } from "@/lib/api";

const LABELS: Record<ShotLabel, string> = {
  catch_and_shoot: "Catch-and-shoot",
  pull_up: "Pull-up",
  form_shot: "Form shot",
  not_a_shot: "Not a shot",
};

const OPTIONS = Object.keys(LABELS) as ShotLabel[];

const BUTTON =
  "rounded-md border border-zinc-200 bg-white px-2.5 py-1 text-xs font-medium text-zinc-700 transition-colors duration-200 hover:bg-zinc-50 disabled:opacity-60";

/** Asks whether we read the shot correctly and saves the user's answer. */
export function ShotLabelPrompt({ clipId }: { clipId: string }) {
  const [state, setState] = useState<ShotLabelState | null>(null);
  const [picking, setPicking] = useState(false);
  const [saving, setSaving] = useState(false);
  const [error, setError] = useState<string | null>(null);

  useEffect(() => {
    let cancelled = false;
    (async () => {
      try {
        const next = await getShotLabel(clipId);
        if (!cancelled) setState(next);
      } catch {
        if (!cancelled) setError("Couldn’t load your answer for this shot.");
      }
    })();
    return () => {
      cancelled = true;
    };
  }, [clipId]);

  async function onAnswer(label: ShotLabel) {
    setSaving(true);
    setError(null);
    try {
      setState(await saveShotLabel(clipId, label));
      setPicking(false);
    } catch (err) {
      setError(err instanceof Error ? err.message : "Could not save your answer");
    } finally {
      setSaving(false);
    }
  }

  if (!state) {
    return error ? <p className="text-xs text-amber-700">{error}</p> : null;
  }

  const { label, predicted_label: predicted } = state;
  const rejecting = picking && !label && predicted !== null;
  const showPicker = picking || (!label && predicted === null);
  const options = rejecting ? OPTIONS.filter((option) => option !== predicted) : OPTIONS;

  let message: string;
  if (label && !picking) {
    message = `Your answer: ${LABELS[label]}.`;
    if (predicted === label) message += " We read it the same way.";
    else if (predicted) message += ` We read it as: ${LABELS[predicted]}.`;
  } else if (showPicker) {
    message =
      predicted === null && !label
        ? "We couldn’t tell what kind of shot this was. What was it?"
        : "What was it?";
  } else {
    message = `We read this as: ${LABELS[predicted!]}. Is that right?`;
  }

  return (
    <div className="space-y-2 rounded-md border border-zinc-100 bg-zinc-50 px-3 py-2">
      <p className="text-xs text-zinc-700" aria-live="polite">
        {message}
      </p>
      <div className="flex flex-wrap gap-2">
        {showPicker ? (
          <>
            {options.map((option) => (
              <button
                key={option}
                type="button"
                disabled={saving}
                aria-pressed={option === label}
                onClick={(event) => {
                  // The picker opens under the cursor, so the second click of a
                  // double-click on Wrong/Change would save an answer nobody chose.
                  if (event.detail > 1) return;
                  void onAnswer(option);
                }}
                className={BUTTON}
              >
                {LABELS[option]}
              </button>
            ))}
            {picking ? (
              <button
                type="button"
                disabled={saving}
                onClick={() => setPicking(false)}
                className="px-1 py-1 text-xs font-medium text-zinc-500 hover:text-zinc-800 disabled:opacity-60"
              >
                Cancel
              </button>
            ) : null}
          </>
        ) : label ? (
          <button type="button" onClick={() => setPicking(true)} className={BUTTON}>
            Change
          </button>
        ) : (
          <>
            <button
              type="button"
              disabled={saving}
              onClick={() => void onAnswer(predicted!)}
              className={BUTTON}
            >
              Right
            </button>
            <button
              type="button"
              disabled={saving}
              onClick={() => setPicking(true)}
              className={BUTTON}
            >
              Wrong
            </button>
          </>
        )}
      </div>
      {error ? (
        <p className="text-xs text-red-600" role="alert">
          {error}
        </p>
      ) : null}
    </div>
  );
}
