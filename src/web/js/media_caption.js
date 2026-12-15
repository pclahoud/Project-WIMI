/**
 * media_caption.js -- one caption per image, shown the same way everywhere
 * (#1031).
 *
 * The owner's decisions: an image carries ONE caption, shared by every entry
 * it is on (1); it shows under the thumbnail on the entry form, in the
 * full-size viewer, on the entry detail page and in both image pickers (2);
 * and it is the image's alt text, falling back to the file name (3).
 *
 * Every page reads the alt text and the caption line through this file, so
 * the four places cannot disagree. A caption is the student's own typed
 * text, so it only ever reaches the page through `textContent` and
 * attribute properties (#548/#588): nothing here builds markup from it.
 *
 * Loaded before media_upload.js, image_browser.js, question_entry.js and
 * entry_detail.js. Exposes `window.WimiMediaCaption`.
 */
(function () {
    'use strict';

    function clean(value) {
        return typeof value === 'string' ? value.trim() : '';
    }

    /** The caption, or '' when the image has none. */
    function caption(item) {
        return clean(item && item.caption);
    }

    /**
     * The image's alt text: its caption, else its name, else the name it was
     * uploaded with (decision 3). `fallback` is for an image with none of
     * the three, which only a damaged row can be.
     */
    function altText(item, fallback) {
        return caption(item)
            || clean(item && item.user_filename)
            || clean(item && item.original_filename)
            || (fallback || 'Image');
    }

    /**
     * A caption line for under an image, or null when the image has no
     * caption (an absent line, not an empty box). Text only.
     *
     * @param {object} item - the serialized image
     * @param {object} [opts] - {tag, className, testid}
     */
    function captionElement(item, opts) {
        const text = caption(item);
        if (!text) return null;
        const o = opts || {};
        const el = document.createElement(o.tag || 'p');
        el.className = 'media-caption' + (o.className ? ' ' + o.className : '');
        if (o.testid) el.setAttribute('data-testid', o.testid);
        el.textContent = text;
        el.title = text;
        return el;
    }

    /** "This caption shows on 3 entries." -- or '' for one entry or none. */
    function sharedLine(entryCount) {
        const n = Number(entryCount) || 0;
        return n > 1 ? `This caption shows on ${n} entries.` : '';
    }

    window.WimiMediaCaption = { caption, altText, captionElement, sharedLine };
})();
