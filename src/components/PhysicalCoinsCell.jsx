import React, { useState } from 'react';
import { useApp } from '../context/AppContext';
import { CheckCircle2, Circle, Undo2, Check } from 'lucide-react';

/**
 * Physical coins for one student (teacher / manager / admin tables).
 *
 * "Received" = coins already handed to the student in real life; "Give N" = the coins they earned from their
 * points that have not been handed over yet. Clicking it marks them as given (the "to give" figure goes
 * back to 0). The virtual coins used in the store are never changed by this.
 */
// Same rule as the server: every 10 points earn 1 coin.
const POINTS_PER_COIN = 10;

const fullName = (s) => `${s.user?.firstName || ''} ${s.user?.lastName || ''}`.trim() || 'this student';

export const PhysicalCoinsCell = ({ student }) => {
  const { handOverCoins, undoCoinHandover, triggerToast } = useApp();
  const [busy, setBusy] = useState(false);

  const given = student.coinsGiven || 0;
  // computed here from the points so it updates the moment points change (the server uses the same rule)
  const toGive = Math.max(0, Math.floor((Number(student.points) || 0) / POINTS_PER_COIN) - given);
  const last = student.lastHandover || 0;
  const name = fullName(student);

  // When / by whom the last hand-over was recorded: lets a teacher settle "I never got my coins".
  const at = student.lastHandoverAt ? new Date(student.lastHandoverAt) : null;
  const lastShort = at ? at.toLocaleDateString(undefined, { day: 'numeric', month: 'short' }) : '';
  const lastTitle = at
    ? `Last hand-over: ${last} coin${last === 1 ? '' : 's'} on ${at.toLocaleDateString(undefined, { day: 'numeric', month: 'long', year: 'numeric' })}${student.lastHandoverBy ? ` by ${student.lastHandoverBy}` : ''}`
    : 'No coins have been handed over to this student yet';

  const run = async (action, confirmText, done) => {
    if (busy || !window.confirm(confirmText)) return;
    setBusy(true);
    try {
      const res = await action(student.id);
      if (res.success) triggerToast(done.title, done.text(res));
      else triggerToast('Could not update physical coins', res.error || 'Please try again.', 'danger');
    } finally {
      setBusy(false);
    }
  };

  const give = () =>
    run(
      handOverCoins,
      `Mark ${toGive} coin${toGive === 1 ? '' : 's'} as physically handed to ${name}?\n\nTheir virtual coins (${student.coins}) will not change.`,
      { title: 'Coins handed over', text: (r) => `${r.handedOver} physical coin${r.handedOver === 1 ? '' : 's'} given to ${name}.` }
    );

  const undo = () =>
    run(
      undoCoinHandover,
      `Undo the last hand-over (${last} coin${last === 1 ? '' : 's'}) for ${name}?\n\nTheir virtual coins will not change.`,
      { title: 'Hand-over undone', text: (r) => `${r.undone} coin${r.undone === 1 ? '' : 's'} are marked as still to give to ${name}.` }
    );

  return (
    <div className="phys-cell" data-label="Physical coins">
      <div className={`phys-line ${given > 0 ? 'has-coins' : ''}`} title={lastTitle}>
        {given > 0 ? <CheckCircle2 className="w-4 h-4" /> : <Circle className="w-4 h-4" />}
        <b>{given}</b>
        <span>received</span>
        {given > 0 && (
          <button type="button" className="phys-undo" onClick={undo} disabled={busy} title="Undo the last hand-over" aria-label={`Undo the last hand-over for ${name}`}>
            <Undo2 className="w-3.5 h-3.5" />
          </button>
        )}
      </div>
      {toGive > 0 ? (
        <button type="button" className="phys-give" onClick={give} disabled={busy} title="Mark these coins as physically handed over">
          Give {toGive} coin{toGive === 1 ? '' : 's'}
        </button>
      ) : given > 0 ? (
        <span className="phys-done">
          <Check className="w-3.5 h-3.5" /> All given
        </span>
      ) : (
        <span className="phys-none">No coins yet</span>
      )}
      {given > 0 && (
        <span className="phys-last" title={lastTitle}>
          Last: {lastShort}
        </span>
      )}
    </div>
  );
};

export default PhysicalCoinsCell;
