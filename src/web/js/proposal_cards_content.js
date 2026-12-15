/**
 * Proposal card kinds for entries, notes, subjects, imports and weights
 * (#984 Wave 4), and images (#1153 Wave 2). Loaded after proposal_cards.js, which looks kinds up on
 * window.ProposalCardKinds when it draws a field.
 *
 * "choice": a question the STUDENT answers on the card, drawn as a
 * <select> of the field's own options. The first-axis question (#605) on
 * an import proposal is one: the assistant never fills it in, its value
 * ships empty ("Choose..."), and the server refuses an Accept until the
 * student has chosen. Labels and options are set with textContent and
 * option.value, never markup.
 */
(function (global) {
    'use strict';

    function optionsOf(field) {
        return Array.isArray(field.options) ? field.options : [];
    }

    function input(field, id) {
        const select = document.createElement('select');
        select.id = id;
        optionsOf(field).forEach((opt) => {
            const option = document.createElement('option');
            option.value = String(opt.value === undefined || opt.value === null ? '' : opt.value);
            option.textContent = String(opt.label || opt.value || '');
            select.appendChild(option);
        });
        select.value = field.value === null || field.value === undefined ? '' : String(field.value);
        return select;
    }

    function value(field) {
        const chosen = optionsOf(field).find((opt) => String(opt.value) === String(field.value));
        const span = document.createElement('span');
        if (!chosen || field.value === '' || field.value === null || field.value === undefined) {
            span.className = 'proposal-field-empty';
            span.textContent = '(not answered)';
        } else {
            span.textContent = String(chosen.label);
        }
        return span;
    }

    /**
     * "image" (#1153 Wave 2): an image an assistant adds or attaches. The
     * store's field carries the image's name as its value and the file's
     * id; the review page's copy adds `thumbnail_url`, a data URL built by
     * the bridge (never bytes in the store's card, so an MCP preview stays
     * small). Drawn as an <img> beside the name, both set as properties,
     * never markup. A file that is not on this computer (a change filed
     * elsewhere) gets a sentence instead of a broken picture.
     */
    function imageValue(field) {
        const wrap = document.createElement('span');
        wrap.className = 'proposal-image';
        const name = field.value === null || field.value === undefined ? '' : String(field.value);
        const src = typeof field.thumbnail_url === 'string' ? field.thumbnail_url : '';
        if (src.indexOf('data:image/') === 0) {
            const img = document.createElement('img');
            img.className = 'proposal-image-picture';
            img.src = src;
            img.alt = name || 'The image';
            img.dataset.testid = 'proposal-image-picture';
            wrap.appendChild(img);
        } else {
            const missing = document.createElement('span');
            missing.className = 'proposal-field-empty';
            missing.dataset.testid = 'proposal-image-missing';
            missing.textContent = 'The image file is not on this computer, so it cannot be shown.';
            wrap.appendChild(missing);
        }
        if (name) {
            const label = document.createElement('span');
            label.className = 'proposal-image-name';
            label.textContent = name;
            wrap.appendChild(label);
        }
        return wrap;
    }

    global.ProposalCardKinds = Object.assign(global.ProposalCardKinds || {}, {
        choice: { input: input, value: value },
        image: { value: imageValue },
    });
})(window);
