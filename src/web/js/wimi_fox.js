/**
 * WIMI the Fox, drawn small (#1090).
 *
 * Owner, 2026-11-21: "the action items ... like how Claude does with its
 * circles spinning ... it would be Wimi the Fox doing different actions".
 * Every fox in the assistant panel comes from this one module: a bust of the
 * fox (the app icon's head, with the mascot's brown deerstalker, teal
 * neckerchief and light brown vest) and one prop per pose. Drawn by hand in
 * the icon's flat shapes on a 32-unit grid, so it reads at 24 px.
 *
 * The fox's own colours are fixed, like the icon's: they are WIMI, not the
 * theme. Anything around the fox uses theme tokens, and so does the one mark
 * that carries a state (the error mark, `--color-error` in assistant.css).
 *
 * Motion lives in assistant.css and runs only on an SVG carrying
 * `wimi-fox--live`; under `prefers-reduced-motion: reduce` it does not run at
 * all and every pose is still. The SVG is decoration (`aria-hidden`): the row
 * says its state in text.
 *
 * Built with createElementNS from the data below, never from markup.
 */
(function () {
    'use strict';

    const NS = 'http://www.w3.org/2000/svg';
    const C = {
        fur: '#f47b26', cream: '#fdf6ec', ink: '#1b2a2f', hat: '#9a6440',
        band: '#6b4228', vest: '#c39a6b', teal: '#1f8a8c', glass: '#cfe9ef',
        paw: '#5a321c',
    };

    // [tag, attributes]. `cls` becomes the class (the animation hook).
    const BUST = [
        ['path', { d: 'M6.5 31C6.5 25 9 22.5 13 22.5S19.5 25 19.5 31Z', fill: C.vest }],
        ['path', { d: 'M9.2 21h7.6L13 25.4Z', fill: C.teal }],
    ];
    const HEAD = [
        ['path', { d: 'M4.8 9.5 3 2l7.3 6Z', fill: C.fur }],
        ['path', { d: 'M5.2 8.2 4.3 4.2l4.3 3.6Z', fill: C.cream }],
        ['path', { d: 'M21.2 9.5 23 2l-7.3 6Z', fill: C.fur }],
        ['path', { d: 'M20.8 8.2l.9-4-4.3 3.6Z', fill: C.cream }],
        ['path', { d: 'M3.9 9.5h18.2l.9 4.3-10 8.4-10-8.4Z', fill: C.fur }],
        ['path', { d: 'M3.7 14.2l6 1.1 3.3 2.5 3.3-2.5 6-1.1-9.3 8Z', fill: C.cream }],
        ['path', { d: 'M6.6 10C6.6 3.5 19.4 3.5 19.4 10Z', fill: C.hat }],
        ['path', { d: 'M13 4.4V9', stroke: C.band, 'stroke-width': '.7' }],
        ['rect', { x: '5.2', y: '8.9', width: '15.6', height: '2', rx: '1', fill: C.band }],
        ['path', { d: 'M9 10.6h8l-1 1.4h-6Z', fill: C.hat }],
        ['circle', { cx: '13', cy: '4.1', r: '.9', fill: C.band }],
        ['circle', { cx: '8.8', cy: '13.4', r: '1.15', fill: C.ink }],
        ['circle', { cx: '17.2', cy: '13.4', r: '1.15', fill: C.ink }],
        ['path', { d: 'M11.9 17.4h2.2L13 18.7Z', fill: C.ink }],
    ];

    const PROPS = {
        // Find, read: the magnifying glass sweeps over the right eye.
        magnify: [['g', { cls: 'wf-sweep' }, [
            ['path', { d: 'M19.6 15.8 24.6 20.8', stroke: C.hat, 'stroke-width': '1.8', 'stroke-linecap': 'round' }],
            ['circle', { cx: '25.2', cy: '21.3', r: '1.7', fill: C.paw, stroke: C.cream, 'stroke-width': '.5' }],
            ['circle', { cx: '17.2', cy: '13.4', r: '3.4', fill: C.glass, 'fill-opacity': '.85', stroke: C.teal, 'stroke-width': '1.1' }],
            ['circle', { cx: '17.2', cy: '13.4', r: '1.5', fill: C.ink }],
        ]]],
        // Click, press a key: a paw taps a button.
        paw: [
            ['path', { d: 'M22.5 29.5h7', stroke: C.teal, 'stroke-width': '1.4', 'stroke-linecap': 'round' }],
            ['circle', { cls: 'wf-ripple', cx: '26', cy: '29.5', r: '2', fill: 'none', stroke: C.teal, 'stroke-width': '.8' }],
            ['g', { cls: 'wf-tap' }, [
                ['ellipse', { cx: '26', cy: '25.4', rx: '2.6', ry: '2.2', fill: C.paw, stroke: C.cream, 'stroke-width': '.5' }],
                ['circle', { cx: '23.7', cy: '22.9', r: '.85', fill: C.paw, stroke: C.cream, 'stroke-width': '.4' }],
                ['circle', { cx: '26', cy: '22.1', r: '.85', fill: C.paw, stroke: C.cream, 'stroke-width': '.4' }],
                ['circle', { cx: '28.3', cy: '22.9', r: '.85', fill: C.paw, stroke: C.cream, 'stroke-width': '.4' }],
            ]],
        ],
        // Type, remember: a pencil on a note.
        pencil: [
            ['rect', { x: '20.5', y: '18.5', width: '9', height: '11', rx: '1', fill: C.cream, stroke: C.band, 'stroke-width': '.6' }],
            ['path', { d: 'M22 21.5h5.5M22 24h3.5', stroke: C.band, 'stroke-width': '.7', 'stroke-linecap': 'round' }],
            ['g', { cls: 'wf-scribble' }, [
                ['path', { d: 'M24.2 26.2 29.6 20.8l1.7 1.7-5.4 5.4Z', fill: C.teal }],
                ['path', { d: 'M24.2 26.2l1.7 1.7-2.6.9Z', fill: C.vest }],
                ['path', { d: 'M23.7 27.7l-.4 1.1 1.1-.4Z', fill: C.ink }],
            ]],
        ],
        // Navigate, back, reload: trotting, with paw prints along the trail.
        trot: [
            ['ellipse', { cls: 'wf-print wf-print-1', cx: '22', cy: '29.6', rx: '1.1', ry: '.9', fill: C.hat }],
            ['ellipse', { cls: 'wf-print wf-print-2', cx: '25.4', cy: '27', rx: '1.1', ry: '.9', fill: C.hat }],
            ['ellipse', { cls: 'wf-print wf-print-3', cx: '28.8', cy: '29.6', rx: '1.1', ry: '.9', fill: C.hat }],
        ],
        // Scroll: a page whose lines move, an arrow under it.
        scroll: [
            ['rect', { x: '21', y: '14.5', width: '9', height: '12.5', rx: '1', fill: C.cream, stroke: C.band, 'stroke-width': '.6' }],
            ['path', { cls: 'wf-lines', d: 'M23 18h5M23 20.5h5M23 23h3.5', stroke: C.band, 'stroke-width': '.7', 'stroke-linecap': 'round' }],
            ['path', { cls: 'wf-chevron', d: 'M23.5 28.4l2 1.8 2-1.8', fill: 'none', stroke: C.teal, 'stroke-width': '1.2', 'stroke-linecap': 'round', 'stroke-linejoin': 'round' }],
        ],
        // Thinking (no tool yet): a question mark; the head tilts.
        think: [['g', { cls: 'wf-wonder' }, [
            ['path', { d: 'M24.8 6.6c0-2.6 4.2-2.6 4.2 0 0 1.8-2.1 1.9-2.1 3.6', fill: 'none', stroke: C.teal, 'stroke-width': '1.4', 'stroke-linecap': 'round' }],
            ['circle', { cx: '26.9', cy: '12.4', r: '.85', fill: C.teal }],
        ]]],
    };

    // Which pose a tool kind takes (app/assistant/actions.py TOOL_KINDS).
    // A kind not listed thinks. One line per new kind.
    const KIND_POSE = {
        find: 'magnify', read: 'magnify', snapshot: 'magnify',
        click: 'paw', key: 'paw',
        type: 'pencil', remember: 'pencil', update_memory: 'pencil', forget: 'pencil',
        navigate: 'trot', back: 'trot', reload: 'trot',
        scroll: 'scroll',
        think: 'think',
    };

    // The error mark: a small disc in the theme's error colour (assistant.css)
    // with an exclamation in the background colour.
    const MARK = ['g', { cls: 'wf-mark' }, [
        ['circle', { cls: 'wf-mark-disc', cx: '5', cy: '27', r: '3.8' }],
        ['path', { cls: 'wf-mark-glyph', d: 'M5 24.9v2.4M5 29.2v.1', 'stroke-width': '1.4', 'stroke-linecap': 'round' }],
    ]];

    function build(parent, shapes) {
        for (const [tag, attrs, children] of shapes) {
            const el = document.createElementNS(NS, tag);
            for (const [name, value] of Object.entries(attrs)) {
                el.setAttribute(name === 'cls' ? 'class' : name, value);
            }
            if (children) build(el, children);
            parent.appendChild(el);
        }
    }

    function poseFor(kind) {
        return KIND_POSE[kind] || 'think';
    }

    /**
     * An <svg> of WIMI in the pose for `kind`.
     * opts.live: animate (assistant.css; never under reduced motion).
     * opts.error: add the error mark.
     * opts.size: CSS pixels, default 24.
     */
    function svg(kind, opts) {
        const o = opts || {};
        const pose = poseFor(kind);
        const el = document.createElementNS(NS, 'svg');
        el.setAttribute('viewBox', '0 0 32 32');
        el.setAttribute('width', String(o.size || 24));
        el.setAttribute('height', String(o.size || 24));
        el.setAttribute('aria-hidden', 'true');
        el.setAttribute('focusable', 'false');
        el.setAttribute('class', 'wimi-fox wimi-fox--' + pose + (o.live ? ' wimi-fox--live' : ''));
        el.dataset.pose = pose;
        const body = document.createElementNS(NS, 'g');
        body.setAttribute('class', 'wf-body');
        build(body, BUST);
        const head = document.createElementNS(NS, 'g');
        head.setAttribute('class', 'wf-head');
        build(head, HEAD);
        body.appendChild(head);
        el.appendChild(body);
        build(el, PROPS[pose]);
        if (o.error) build(el, [MARK]);
        return el;
    }

    window.WimiFox = { svg: svg, poseFor: poseFor, KIND_POSE: KIND_POSE };
})();
