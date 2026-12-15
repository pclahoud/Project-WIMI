/**
 * The Assistant changes page's logic, shared by the Assistant changes page
 * and the dialog the assistant panel's "Assistant changes" opens over any
 * page (#1077 change 3).
 *
 * #1117 Wave 5: the list is a HISTORY of what the assistant did. Two
 * sections, each drawn only when it has something:
 *
 *   - "Waiting for your answer": pending changes (a removal, which asks
 *     first, and a change filed by the command-line server while WIMI was
 *     closed), by batch, with Accept, Reject and Accept the rest;
 *   - "What the assistant did": everything else, newest batch first, each
 *     change saying what happened to it and when, an applied one with its
 *     own Undo (undoAssistantProposal), and each batch with Undo this batch.
 *
 * A redraw keeps any card whose status (and whether it can be undone) has
 * not changed, so a field the student is part way through editing is never
 * wiped by a change arriving (#60's update() rule).
 *
 *     const review = ProposalsReview.create({
 *         list, empty, status,      // the host's nodes
 *         headingLevel,             // the sections' level, default 2
 *         onDrawn,                  // (batches) => void, optional
 *     });
 *     await review.reload();
 *
 * Every word an assistant wrote reaches the page through proposal_cards.js,
 * which builds nodes and sends rich text through rich_html.js; this file
 * writes only textContent.
 */
(function (global) {
    'use strict';

    function create(opts) {
        opts = opts || {};

        const cardsById = new Map();   // id -> card node, as last drawn
        let loading = null;
        let reloadQueued = false;

        function say(message, isError) {
            const status = opts.status;
            if (!status) return;
            status.textContent = message || '';
            status.classList.toggle('is-error', !!isError);
        }

        function reuseCard(proposal) {
            const node = cardsById.get(proposal.id);
            // #1203 Wave 6: an Anki change also moves while its status
            // stands still (being made, being undone, a job's sentence).
            if (node && node.dataset.status === proposal.status &&
                    node.dataset.canUndo === (proposal.can_undo ? '1' : '0') &&
                    (node.dataset.remoteState || '') === ProposalCards.remoteState(proposal)) {
                ProposalCards.refreshState(node, proposal);
                return node;
            }
            return null;
        }

        const sectionLevel = Number(opts.headingLevel) || 2;

        const handlers = {
            reuseCard: reuseCard,
            batchLevel: sectionLevel + 1,

            async onAccept(proposal, edits, card) {
                const changed = card.dataset.dirty === '1';
                const payload = {};
                if (changed) payload[proposal.id] = edits;
                try {
                    // A removal is accepted where it asks (#1117 Wave 2),
                    // the Calendar's plans included.
                    const out = await api.acceptProposals([proposal.id], payload,
                        proposal.asks_first ? 'asked' : undefined);
                    const anki = (out && out.anki) || {};
                    if ((anki.started || []).indexOf(proposal.id) !== -1) {
                        // #1203 Wave 6: made by WIMI's Anki worker; the card
                        // shows it under way and then how it ended.
                        say('Accepted. WIMI is making this change in Anki: ' +
                            (proposal.sentence || proposal.title));
                    } else {
                        say('Accepted: ' + (proposal.sentence || proposal.title));
                    }
                } catch (err) {
                    say(err.message, true);
                }
                await reload();
            },

            // scope: null, or 'not_related' from a relation card's Never related
            // (#1007 Wave 1), which also records the pair in m027.
            async onReject(proposal, note, card, scope) {
                try {
                    const result = await api.rejectProposal(proposal.id, note, scope || null);
                    let message = 'Rejected: ' + (proposal.sentence || proposal.title);
                    if (result && result.never_related) {
                        message += ' Marked as never related, so this pair will not be proposed again with this type.';
                    }
                    const failed = (result && result.failed) || [];
                    if (failed.length) {
                        message += ' ' + failed.length + ' proposal' +
                            (failed.length === 1 ? ' that depended on it was' : 's that depended on it were') +
                            ' marked as not applied.';
                    }
                    say(message);
                } catch (err) {
                    say(err.message, true);
                }
                await reload();
            },

            async onAcceptRest(batch) {
                try {
                    const result = await api.acceptRestOfBatch(batch.id);
                    const parts = ['Accepted ' + result.applied.length + '.'];
                    if (result.stale.length) {
                        parts.push('Left out because they are out of date: ' +
                            result.stale.map((s) => s.name).join('; ') + '.');
                    }
                    if (result.failed && result.failed.length) {
                        parts.push('Not applied, because they depend on one left out: ' +
                            result.failed.map((s) => s.name).join('; ') + '.');
                    }
                    if (result.elsewhere && result.elsewhere.length) {
                        parts.push('Left for you to accept in the Calendar: ' +
                            result.elsewhere.map((s) => s.name).join('; ') + '.');
                    }
                    if (result.waiting && result.waiting.length) {
                        parts.push('Left as they are, because WIMI cannot accept them now' +
                            ' (you can reject them): ' +
                            result.waiting.map((s) => s.name).join('; ') + '.');
                    }
                    say(parts.join(' '));
                } catch (err) {
                    say(err.message, true);
                }
                await reload();
            },

            // #1117 Wave 5: one change, and what depends on it, all or
            // nothing; the store's sentence says what it kept and why.
            async onUndoOne(proposal) {
                try {
                    const result = await api.undoAssistantProposal(proposal.id);
                    say(result.message);
                } catch (err) {
                    say(err.message, true);
                }
                await reload();
            },

            // #1203 Wave 6 (owner's Q15): open Anki's browser at what an
            // Anki change touched. It changes nothing, so the list is not
            // reloaded; the answer is said in the status line.
            async onShowInAnki(proposal, button) {
                if (button) button.disabled = true;
                say('Asking Anki to show it…');
                try {
                    await api.showAssistantChangeInAnki(proposal.id);
                    say("Shown in Anki's browser.");
                } catch (err) {
                    say(err && err.kind === 'unavailable'
                        ? 'Anki is not open, so nothing could be shown. Open Anki, then press Show in Anki again.'
                        : 'Anki could not show it: ' + ((err && err.message) || err), true);
                } finally {
                    if (button) button.disabled = false;
                }
            },

            async onUndo(batch) {
                try {
                    const result = await api.undoAssistantBatch(batch.id);
                    say(result.message);
                } catch (err) {
                    say(err.message, true);
                }
                await reload();
            },
        };

        // #1117 Wave 2: a dialog opened for a removal shows only those cards
        // (opts.only() gives their ids, or null for every batch), with no
        // batch-wide buttons, since the rest of the batch is not on screen.
        function shown(batches) {
            const only = typeof opts.only === 'function' ? opts.only() : null;
            if (!only) return batches;
            return batches.map((batch) => Object.assign({}, batch, {
                can_undo: false,
                proposals: (batch.proposals || []).filter((p) => only.has(p.id)),
            })).filter((batch) => batch.proposals.length > 0);
        }

        // The batches split into their waiting and finished changes.
        function part(batches, waiting) {
            return batches.map((batch) => Object.assign({}, batch, {
                can_undo: waiting ? false : batch.can_undo,
                proposals: (batch.proposals || []).filter(
                    (p) => (p.status === 'pending') === waiting),
            })).filter((batch) => batch.proposals.length > 0);
        }

        function section(key, title, intro, batches, partName) {
            const headingId = 'proposals-section-' + key + '-' + (opts.idSuffix || 'page');
            const node = document.createElement('section');
            node.className = 'proposals-section';
            node.dataset.section = key;
            node.dataset.testid = 'proposals-section-' + key;
            node.setAttribute('aria-labelledby', headingId);
            const heading = document.createElement('h' + Math.min(6, sectionLevel));
            heading.className = 'proposals-section-title';
            heading.id = headingId;
            heading.textContent = title;
            node.appendChild(heading);
            if (intro) {
                const p = document.createElement('p');
                p.className = 'proposals-section-intro';
                p.textContent = intro;
                node.appendChild(p);
            }
            batches.forEach((batch) => node.appendChild(
                ProposalCards.renderBatch(batch, handlers, partName)));
            return node;
        }

        function draw(data) {
            const list = opts.list;
            const batches = shown((data && data.batches) || []);
            const waiting = part(batches, true);
            const done = part(batches, false);
            const fresh = document.createDocumentFragment();
            if (waiting.length) {
                fresh.appendChild(section('waiting', 'Waiting for your answer',
                    'A removal asks you first. A change that needs an answer from you, ' +
                    'and one from a server with no WIMI window, wait here too. ' +
                    'Nothing in this section happens until you accept it.',
                    waiting, 'waiting'));
            }
            if (done.length) {
                fresh.appendChild(section('history', 'What the assistant did', null,
                    done, 'history'));
            }
            list.replaceChildren(fresh);
            cardsById.clear();
            list.querySelectorAll('.proposal-card').forEach((card) => {
                cardsById.set(Number(card.dataset.proposalId), card);
            });
            if (opts.empty) opts.empty.hidden = batches.length > 0;
            if (typeof opts.onDrawn === 'function') opts.onDrawn(batches);
        }

        async function reload() {
            if (loading) {
                reloadQueued = true;
                return loading;
            }
            loading = (async () => {
                try {
                    draw(await api.getAssistantProposals());
                } catch (err) {
                    say("WIMI could not read the assistant's changes: " + err.message, true);
                } finally {
                    loading = null;
                }
            })();
            await loading;
            if (reloadQueued) {
                reloadQueued = false;
                await reload();
            }
        }

        return {
            reload: reload,
            say: say,
            handlers: handlers,
            clear: function () { cardsById.clear(); },
        };
    }

    global.ProposalsReview = { create: create };
})(window);
