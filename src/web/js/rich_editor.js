/**
 * Rich Editor Component for WIMI
 * A reusable TinyMCE-based rich text editor with math, tables, and formatting support
 *
 * Dependencies (loaded via HTML):
 * - lib/tinymce/tinymce.min.js (core)
 * - lib/katex/katex.min.js, katex.min.css (math)
 *
 * Features:
 * - Rich text formatting (bold, italic, underline, strikethrough)
 * - Text color and background color (NEW - was missing in Quill)
 * - Headers (H1, H2, H3, H4, H5, H6)
 * - Lists (ordered and unordered)
 * - Blockquotes and code blocks
 * - Links
 * - Math equations via KaTeX
 * - Tables with full editing (built-in, no custom DOM manipulation needed)
 *
 * Keyboard Shortcuts:
 * - Ctrl+B: Bold
 * - Ctrl+I: Italic
 * - Ctrl+U: Underline
 * - Ctrl+K: Insert link
 * - Ctrl+Z: Undo
 * - Ctrl+Y: Redo
 */

class RichEditor {
    /**
     * Create a RichEditor instance
     * @param {HTMLElement|string} container - DOM element or selector for the editor container
     * @param {Object} options - Configuration options
     * @param {string} options.placeholder - Placeholder text when editor is empty
     * @param {Object|string} options.initialContent - Initial content (HTML string or legacy object)
     * @param {Function} options.onChange - Callback when content changes
     * @param {boolean} options.readOnly - Start in read-only mode (default: false)
     */
    constructor(container, options = {}) {
        // Resolve container element
        if (typeof container === 'string') {
            this.container = document.querySelector(container);
        } else {
            this.container = container;
        }

        if (!this.container) {
            throw new Error('RichEditor: Container element not found');
        }

        // Store options
        this.placeholder = options.placeholder || 'Enter text here...';
        this.initialContent = options.initialContent || null;
        this.onChange = options.onChange || null;
        // Called on TinyMCE's `input` event: typing or pasting by the
        // student, which setContent() never fires (#1117 Wave 3 reads it as
        // the student's edit of a field the assistant filled, which clears
        // that field's "Entered by the AI assistant" bubble).
        this.onInput = options.onInput || null;
        // Fired once, after the ``init`` event has applied any content
        // queued through setContent() before TinyMCE was ready. Until
        // then isEmpty()/getContent() answer for an empty editor, so a
        // caller that derives state from the editor's contents has to be
        // told when those answers become true. Distinct from onChange
        // because nothing the *user* did has changed.
        this.onReady = options.onReady || null;
        this.readOnly = options.readOnly || false;
        // Editor height in px.
        //
        // This is the option that actually decides how tall an editor
        // looks. The ``autoresize`` plugin is NOT loaded, so TinyMCE's
        // min_height/max_height are inert and its own 400px default for
        // ``height`` wins -- which is why every editor came out the same
        // size regardless of CSS min-heights on the iframe. min/max are
        // still passed so they take effect if autoresize is ever added.
        this.height = options.height || 400;
        this.minHeight = options.minHeight || 200;
        this.maxHeight = options.maxHeight || 500;

        // Editor state
        this.editor = null;
        this.isInitialized = false;
        this.editorId = 'tinymce-editor-' + this._generateId();
        this._pendingContent = null;  // Queue for content set before editor is ready

        // Initialize
        this._init();
    }

    /**
     * Initialize the editor
     */
    _init() {
        // Check for TinyMCE
        if (typeof tinymce === 'undefined') {
            console.error('RichEditor: TinyMCE library not loaded');
            this._showError('TinyMCE editor library not loaded. Please check script includes.');
            return;
        }

        // Create editor container structure
        this._createEditorStructure();

        // Initialize TinyMCE
        this._initTinyMCE();
    }

    /**
     * Create the editor DOM structure
     */
    _createEditorStructure() {
        // Add editor class to container
        this.container.classList.add('rich-editor-wrapper');

        // Create textarea for TinyMCE
        this.editorElement = document.createElement('textarea');
        this.editorElement.id = this.editorId;
        this.editorElement.className = 'rich-editor-textarea';

        // Clear and append
        this.container.innerHTML = '';
        this.container.appendChild(this.editorElement);
    }

    /**
     * Initialize TinyMCE editor
     */
    _initTinyMCE() {
        const self = this;

        tinymce.init({
            selector: '#' + this.editorId,
            base_url: '../lib/tinymce',
            license_key: 'gpl',

            // Plugins
            plugins: 'lists advlist table link code autolink searchreplace charmap',

            // Toolbar configuration
            toolbar: [
                'undo redo | blocks | bold italic underline strikethrough | forecolor backcolor',
                'bullist numlist | blockquote | link table | math | removeformat code'
            ].join(' | '),

            // Menu bar - disabled for cleaner UI
            menubar: false,

            // Status bar - disabled
            statusbar: false,

            // Content styling
            content_css: '../lib/katex/katex.min.css',
            content_style: `
                body {
                    font-family: -apple-system, BlinkMacSystemFont, 'Segoe UI', Roboto, 'Helvetica Neue', Arial, sans-serif;
                    font-size: 15px;
                    line-height: 1.6;
                    color: #1a1a1a;
                    padding: 16px;
                    margin: 0;
                }
                p { margin: 0 0 1em 0; }
                h1, h2, h3, h4, h5, h6 { margin: 1em 0 0.5em 0; font-weight: 600; }
                h1 { font-size: 2em; }
                h2 { font-size: 1.5em; }
                h3 { font-size: 1.25em; }
                h4 { font-size: 1.1em; }
                h5 { font-size: 1em; }
                h6 { font-size: 0.9em; }
                ul, ol { margin: 0 0 1em 0; padding-left: 2em; }
                blockquote {
                    margin: 1em 0;
                    padding: 0.5em 1em;
                    border-left: 4px solid #6366f1;
                    background: #f8fafc;
                    color: #475569;
                }
                pre {
                    background: #1e293b;
                    color: #e2e8f0;
                    padding: 1em;
                    border-radius: 6px;
                    overflow-x: auto;
                    font-family: 'SF Mono', Monaco, 'Cascadia Code', monospace;
                    font-size: 0.9em;
                }
                code {
                    background: #f1f5f9;
                    padding: 0.2em 0.4em;
                    border-radius: 3px;
                    font-family: 'SF Mono', Monaco, 'Cascadia Code', monospace;
                    font-size: 0.9em;
                }
                table {
                    border-collapse: collapse;
                    width: 100%;
                    margin: 1em 0;
                }
                table td, table th {
                    border: 1px solid #e2e8f0;
                    padding: 8px 12px;
                    text-align: left;
                }
                table th {
                    background: #f8fafc;
                    font-weight: 600;
                }
                table tr:hover td {
                    background: #f8fafc;
                }
                a { color: #6366f1; text-decoration: none; }
                a:hover { text-decoration: underline; }
                .math-tex {
                    display: inline-block;
                    padding: 2px 4px;
                    background: #f8fafc;
                    border-radius: 3px;
                    cursor: pointer;
                }
                .math-tex:hover {
                    background: #e2e8f0;
                }
                img {
                    max-width: 100%;
                    height: auto;
                }
            `,

            // Block formats (heading dropdown)
            block_formats: 'Paragraph=p; Heading 1=h1; Heading 2=h2; Heading 3=h3; Heading 4=h4; Heading 5=h5; Heading 6=h6',

            // Table options
            //
            // ``table_toolbar`` is deliberately empty. The table plugin
            // registers its cell toolbar anchored to the ``<table>``
            // element (``position: 'node'``), and once a table is taller
            // than the editor's visible area neither the table's top nor
            // its bottom edge is on screen -- the positioner then falls
            // back to an inset placement against the editor's own bounds
            // and pins the toolbar to the bottom edge of the editor,
            // hundreds of pixels from the cell the caret is in (#20).
            // Emptying the option stops the plugin registering at all;
            // ``setup`` below re-registers the same items anchored to the
            // selection. It has to be done this way round because the
            // silver theme snapshots the context-toolbar registry when it
            // renders its UI, which is after plugins initialise -- a
            // second ``addContextToolbar('table', ...)`` from an ``init``
            // handler would land too late to be seen.
            table_toolbar: '',
            table_responsive_width: true,
            table_default_attributes: {
                border: '1'
            },
            table_default_styles: {
                'border-collapse': 'collapse',
                'width': '100%'
            },

            // Ensure tables and all elements are valid (not stripped on load/save)
            valid_elements: '*[*]',  // Allow all elements and attributes
            extended_valid_elements: 'table[*],tbody[*],thead[*],tr[*],td[*],th[*],span[*],div[*]',
            valid_children: '+body[style|table],+table[tbody|thead|tr],+tr[td|th]',

            // Prevent HTML cleanup that might strip tables
            verify_html: false,
            cleanup: false,
            remove_trailing_brs: false,

            // Paste handling
            paste_data_images: true,
            paste_webkit_styles: 'none',
            paste_remove_styles_if_webkit: true,

            // Sizing. height is the effective one; see the constructor.
            height: this.height,
            min_height: this.minHeight,
            max_height: this.maxHeight,
            autoresize_bottom_margin: 20,

            // Placeholder
            placeholder: this.placeholder,

            // Read-only mode
            readonly: this.readOnly,

            // Skin - use oxide for light mode
            skin: 'oxide',

            // Setup callback for custom buttons and events
            setup: (editor) => {
                self.editor = editor;

                // Table cell toolbar, anchored to the selection rather
                // than to the table (see table_toolbar above). Registered
                // here in setup() so it survives plugin initialisation;
                // the items are the table plugin's own defaults.
                editor.ui.registry.addContextToolbar('tablecells', {
                    predicate: (node) => editor.dom.is(node, 'table')
                        && editor.getBody().contains(node)
                        && editor.dom.isEditable(node.parentNode),
                    items: 'tableprops tabledelete'
                        + ' | tableinsertrowbefore tableinsertrowafter tabledeleterow'
                        + ' | tableinsertcolbefore tableinsertcolafter tabledeletecol',
                    scope: 'node',
                    position: 'selection'
                });

                // Register custom math button
                editor.ui.registry.addButton('math', {
                    icon: 'formula',
                    tooltip: 'Insert Math Equation (LaTeX)',
                    onAction: () => self._showMathDialog()
                });

                // Add formula icon if not present
                editor.ui.registry.addIcon('formula', '<svg width="24" height="24" viewBox="0 0 24 24"><path d="M7 2v2h1v14H7v2h6v-2h-1V4h1V2H7zm10 0v2h-1v14h1v2h-6v-2h1V4h-1V2h6z"/></svg>');

                // An image copied from a web page pastes as the image (#941).
                // "Copy image" puts the bitmap AND an HTML flavour holding
                // <img src="https://..."> on the clipboard, and TinyMCE takes
                // the HTML. WIMI's file:// pages may not load remote URLs
                // (LocalContentCanAccessRemoteUrls is off, a security control),
                // so that image was always broken. Owner, 2026-11-09: store the
                // image itself, as a pasted screenshot is, and drop the link.
                // Only when the HTML is nothing but images: a copied passage
                // with text in it is left to TinyMCE untouched.
                editor.on('paste', (e) => {
                    const data = e.clipboardData;
                    const file = data && RichEditor.pastedImageFile(data);
                    if (!file) return;
                    if (!RichEditor.htmlIsOnlyImages(data.getData('text/html'))) return;
                    e.preventDefault();
                    const reader = new FileReader();
                    reader.onload = () => {
                        editor.insertContent(editor.dom.createHTML('img', { src: reader.result }));
                        if (self.onChange) self.onChange();
                    };
                    reader.readAsDataURL(file);
                });

                // Handle content change
                editor.on('change', () => {
                    if (self.onChange) {
                        self.onChange();
                    }
                });

                editor.on('input', () => {
                    if (self.onInput) self.onInput();
                });

                // A key that cannot change the content is not a change. The
                // entry form steps to another entry on Alt+PageDown (#1030);
                // with the caret in an editor, releasing those keys after the
                // next entry has loaded marked that entry dirty, so the next
                // step stopped at the unsaved-changes question.
                // Nor is a key that only moves the caret (2026-11-27): with
                // Left and Right stepping between entries from the page, a
                // caret moved in an editor left the entry marked unsaved, so
                // the next Right stopped at the unsaved-changes question.
                const NOT_AN_EDIT = new Set(['Alt', 'Control', 'Shift', 'Meta', 'PageUp', 'PageDown',
                    'ArrowLeft', 'ArrowRight', 'ArrowUp', 'ArrowDown', 'Home', 'End',
                    'Escape', 'CapsLock']);
                editor.on('keyup', (e) => {
                    if (e && NOT_AN_EDIT.has(e.key)) return;
                    // Nor is releasing a Ctrl/Meta+Shift chord: Got it right's
                    // Ctrl+Shift+G (#831 Wave 2) saves and opens the next slot,
                    // and its G released here marked that fresh slot dirty. A
                    // chord that does edit (redo, paste) fires TinyMCE's own
                    // change/input event, which still reaches onChange.
                    if (e && (e.ctrlKey || e.metaKey) && e.shiftKey
                            && typeof e.key === 'string' && e.key.length === 1) return;
                    if (self.onChange) {
                        self.onChange();
                    }
                });

                // Forward Ctrl/Meta+Shift chords to the parent document (#848).
                // A keydown inside the editing iframe never reaches the page's
                // own listeners, so a page-level shortcut would work everywhere
                // except where the student is typing. This file knows no
                // shortcut by name: it re-emits the chord as a cancelable
                // `wimi:editor-shortcut` CustomEvent on `document`, carrying the
                // key and modifiers, and a page listener that calls
                // preventDefault() on it cancels the original press. Plain keys
                // and Ctrl-only chords (TinyMCE's own Ctrl+B and friends) are
                // not forwarded; Escape is, so a dialog holding one of these
                // editors can close from inside it, unless TinyMCE already
                // used the press for a menu of its own. Alt+PageUp and
                // Alt+PageDown are forwarded too (#1030): the entry form steps
                // between entries on them, and inside an editor neither has a
                // meaning of its own.
                editor.on('keydown', (e) => {
                    if (typeof e.key !== 'string') return;
                    const isEscape = e.key === 'Escape'
                        && !(typeof e.isDefaultPrevented === 'function' && e.isDefaultPrevented());
                    const isChord = (e.ctrlKey || e.metaKey) && e.shiftKey && e.key.length === 1;
                    const isPaging = e.altKey && !e.ctrlKey && !e.metaKey
                        && (e.key === 'PageUp' || e.key === 'PageDown');
                    if (!isEscape && !isChord && !isPaging) return;
                    const forwarded = new CustomEvent('wimi:editor-shortcut', {
                        bubbles: false,
                        cancelable: true,
                        detail: {
                            key: e.key,
                            code: e.code,
                            ctrlKey: !!e.ctrlKey,
                            shiftKey: !!e.shiftKey,
                            altKey: !!e.altKey,
                            metaKey: !!e.metaKey
                        }
                    });
                    if (!document.dispatchEvent(forwarded)) {
                        e.preventDefault();
                        e.stopPropagation();
                    }
                });

                // When editor is ready
                editor.on('init', () => {
                    console.log('[RichEditor] TinyMCE init event fired, editor is ready');
                    self.isInitialized = true;

                    // Set initial content if provided
                    if (self.initialContent) {
                        console.log('[RichEditor] Setting initial content');
                        self._setContentInternal(self.initialContent);
                    }

                    // Set any pending content that was queued before init
                    if (self._pendingContent !== null) {
                        console.log('[RichEditor] Setting pending content that was queued before init');
                        self._setContentInternal(self._pendingContent);
                        self._pendingContent = null;
                    }

                    // Apply theme colors to iframe content
                    self._updateContentTheme();

                    // Watch for theme changes on :root style attribute
                    self._themeObserver = new MutationObserver(() => {
                        self._updateContentTheme();
                    });
                    self._themeObserver.observe(document.documentElement, {
                        attributes: true,
                        attributeFilter: ['style']
                    });

                    // Handle math equation clicks for editing
                    editor.on('click', (e) => {
                        const mathEl = e.target.closest('.math-tex');
                        if (mathEl) {
                            const formula = mathEl.getAttribute('data-formula');
                            if (formula) {
                                self._showMathDialog(formula, mathEl);
                            }
                        }
                    });

                    // Last: the editor now answers isEmpty()/getContent()
                    // truthfully, and any queued content is in it.
                    if (self.onReady) {
                        self.onReady();
                    }
                });
            }
        });
    }

    /**
     * Show math equation dialog
     * @param {string} existingFormula - Optional existing formula to edit
     * @param {HTMLElement} existingElement - Optional existing math element to replace
     */
    _showMathDialog(existingFormula = '', existingElement = null) {
        // Check if KaTeX is available
        if (typeof katex === 'undefined') {
            alert('Math rendering (KaTeX) is not available. Please check if the library is loaded.');
            return;
        }

        // Create modal dialog
        const modal = document.createElement('div');
        modal.className = 'rich-editor-math-modal';
        modal.innerHTML = `
            <div class="rich-editor-math-backdrop"></div>
            <div class="rich-editor-math-dialog" data-modal-surface role="dialog"
                 aria-modal="true" aria-labelledby="rich-editor-math-title">
                <div class="rich-editor-math-header">
                    <h2 id="rich-editor-math-title">${existingFormula ? 'Edit' : 'Insert'} Math Equation</h2>
                    <button type="button" class="rich-editor-math-close" aria-label="Close">&times;</button>
                </div>
                <div class="rich-editor-math-body">
                    <label for="latex-input">LaTeX Expression:</label>
                    <input type="text"
                           id="latex-input"
                           class="rich-editor-math-input"
                           placeholder="e.g., E = mc^2 or \\frac{-b \\pm \\sqrt{b^2-4ac}}{2a}"
                           value="${WimiEscape.attr(existingFormula)}"
                           autocomplete="off">
                    <div class="rich-editor-math-preview-label">Preview:</div>
                    <div class="rich-editor-math-preview"></div>
                    <div class="rich-editor-math-examples">
                        <span class="rich-editor-math-examples-label">Examples:</span>
                        <button type="button" data-latex="E = mc^2">E = mc^2</button>
                        <button type="button" data-latex="\\frac{a}{b}">Fraction</button>
                        <button type="button" data-latex="\\sqrt{x}">Square Root</button>
                        <button type="button" data-latex="x^{n}">Power</button>
                        <button type="button" data-latex="\\sum_{i=1}^{n}">Sum</button>
                        <button type="button" data-latex="\\int_{a}^{b}">Integral</button>
                    </div>
                </div>
                <div class="rich-editor-math-footer">
                    ${existingFormula ? '<button type="button" class="btn btn-danger btn-sm rich-editor-math-delete">Delete</button>' : ''}
                    <button type="button" class="btn btn-secondary btn-sm rich-editor-math-cancel">Cancel</button>
                    <button type="button" class="btn btn-primary btn-sm rich-editor-math-insert">${existingFormula ? 'Update' : 'Insert'}</button>
                </div>
            </div>
        `;

        document.body.appendChild(modal);

        // Get elements
        const input = modal.querySelector('.rich-editor-math-input');
        const preview = modal.querySelector('.rich-editor-math-preview');
        const insertBtn = modal.querySelector('.rich-editor-math-insert');
        const cancelBtn = modal.querySelector('.rich-editor-math-cancel');
        const deleteBtn = modal.querySelector('.rich-editor-math-delete');
        const closeBtn = modal.querySelector('.rich-editor-math-close');
        const backdrop = modal.querySelector('.rich-editor-math-backdrop');
        const exampleBtns = modal.querySelectorAll('.rich-editor-math-examples button');

        // Update preview
        const updatePreview = () => {
            const latex = input.value.trim();
            if (!latex) {
                preview.innerHTML = '<span class="placeholder">Enter LaTeX above to see preview</span>';
                return;
            }

            try {
                katex.render(latex, preview, {
                    throwOnError: false,
                    displayMode: true
                });
            } catch (e) {
                // A KaTeX error message quotes the input it failed on (#548).
                const error = document.createElement('span');
                error.className = 'error';
                error.textContent = `Invalid LaTeX: ${e.message}`;
                preview.replaceChildren(error);
            }
        };

        // Initial preview
        if (existingFormula) {
            updatePreview();
        }

        // Close modal
        const closeModal = () => {
            modal.remove();
            this.editor.focus();
        };

        // Create math HTML element
        const createMathHtml = (latex) => {
            const container = document.createElement('span');
            container.className = 'math-tex';
            container.setAttribute('data-formula', latex);
            container.setAttribute('contenteditable', 'false');

            try {
                katex.render(latex, container, {
                    throwOnError: false,
                    displayMode: false
                });
            } catch (e) {
                container.textContent = latex;
            }

            return container.outerHTML;
        };

        // Insert/update formula
        const insertFormula = () => {
            const latex = input.value.trim();
            if (!latex) {
                input.focus();
                return;
            }

            const mathHtml = createMathHtml(latex);

            if (existingElement) {
                // Update existing element
                existingElement.outerHTML = mathHtml;
            } else {
                // Insert at cursor
                this.editor.insertContent(mathHtml + '&nbsp;');
            }

            closeModal();
        };

        // Delete formula
        const deleteFormula = () => {
            if (existingElement) {
                existingElement.remove();
            }
            closeModal();
        };

        // Event listeners
        input.addEventListener('input', updatePreview);
        input.addEventListener('keydown', (e) => {
            if (e.key === 'Enter') {
                e.preventDefault();
                insertFormula();
            }
            if (e.key === 'Escape') {
                closeModal();
            }
        });

        exampleBtns.forEach(btn => {
            btn.addEventListener('click', () => {
                input.value = btn.dataset.latex;
                updatePreview();
                input.focus();
            });
        });

        insertBtn.addEventListener('click', insertFormula);
        cancelBtn.addEventListener('click', closeModal);
        if (deleteBtn) {
            deleteBtn.addEventListener('click', deleteFormula);
        }
        closeBtn.addEventListener('click', closeModal);
        backdrop.addEventListener('click', closeModal);

        // Focus input
        setTimeout(() => input.focus(), 100);
    }

    /**
     * Read current CSS variable values from the parent document
     * @returns {Object} Theme color values
     */
    _getThemeColors() {
        const cs = getComputedStyle(document.documentElement);
        const get = (name, fallback) => cs.getPropertyValue(name).trim() || fallback;
        return {
            textPrimary:   get('--text-primary', '#1a1a1a'),
            textSecondary: get('--text-secondary', '#475569'),
            textMuted:     get('--text-muted', '#64748b'),
            bgPrimary:     get('--bg-primary', '#ffffff'),
            bgSecondary:   get('--bg-secondary', '#f8fafc'),
            bgTertiary:    get('--bg-tertiary', '#f1f5f9'),
            borderColor:   get('--border-color', '#e2e8f0'),
            colorPrimary:  get('--color-primary', '#6366f1'),
        };
    }

    /**
     * Inject/update theme-aware styles into the TinyMCE iframe.
     * Called after init and whenever the parent theme changes.
     */
    _updateContentTheme() {
        if (!this.editor || !this.isInitialized) return;

        const doc = this.editor.getDoc();
        if (!doc) return;

        const c = this._getThemeColors();

        // Scale editor font size with global font size preference
        const scale = (window.wimiPreferences && window.wimiPreferences.font_size_scale)
            ? window.wimiPreferences.font_size_scale
            : 1.0;
        const baseFontSize = Math.round(15 * scale);

        const css = `
            body { color: ${c.textPrimary}; background: ${c.bgPrimary}; font-size: ${baseFontSize}px; }
            blockquote { background: ${c.bgSecondary}; color: ${c.textSecondary}; border-left-color: ${c.colorPrimary}; }
            code { background: ${c.bgTertiary}; }
            table td, table th { border-color: ${c.borderColor}; }
            table th { background: ${c.bgSecondary}; }
            table tr:hover td { background: ${c.bgSecondary}; }
            a { color: ${c.colorPrimary}; }
            .math-tex { background: ${c.bgSecondary}; }
            .math-tex:hover { background: ${c.bgTertiary}; }
            /* The empty editor's hint. TinyMCE's own content skin paints it a
               fixed dark navy, invisible on a dark theme's background. */
            .mce-content-body[data-mce-placeholder]:not(.mce-visualblocks)::before { color: ${c.textMuted}; }
        `;

        let styleEl = doc.getElementById('wimi-theme-override');
        if (!styleEl) {
            styleEl = doc.createElement('style');
            styleEl.id = 'wimi-theme-override';
            doc.head.appendChild(styleEl);
        }
        styleEl.textContent = css;
    }

    /**
     * Generate a unique ID
     */
    _generateId() {
        return Math.random().toString(36).substring(2, 9);
    }

    /**
     * Show an error message in the container
     */
    _showError(message) {
        this.container.innerHTML = `
            <div class="rich-editor-error">
                <span class="rich-editor-error-icon">!</span>
                <span class="rich-editor-error-message">${message}</span>
            </div>
        `;
    }

    // ========== Public Methods ==========

    /**
     * Get the editor content
     * @returns {Object} Content object with delta (null for TinyMCE) and html properties
     */
    /**
     * The first image file on a paste's clipboard, or null (#941).
     */
    static pastedImageFile(clipboardData) {
        const items = clipboardData.items ? Array.from(clipboardData.items) : [];
        for (const item of items) {
            if (item.kind === 'file' && /^image\//.test(item.type)) {
                const file = item.getAsFile();
                if (file) return file;
            }
        }
        return null;
    }

    /**
     * True when pasted HTML holds at least one image and no text (#941).
     * Empty HTML (a screenshot) is false: TinyMCE already embeds that.
     */
    static htmlIsOnlyImages(html) {
        if (!html) return false;
        // DOMParser gives an inert document: no image loads, no script runs.
        const body = new DOMParser().parseFromString(html, 'text/html').body;
        if (!body) return false;
        body.querySelectorAll('style, script').forEach((n) => n.remove());
        return body.querySelector('img') !== null && body.textContent.trim() === '';
    }

    getContent() {
        if (!this.editor || !this.isInitialized) {
            // TinyMCE has not mounted yet, so it holds nothing to read
            // back — but this object usually does, in the content that
            // setContent() queued or the constructor's initialContent.
            // Answering '' here is what let a save landing in the window
            // between mount and `init` persist a blank over a real note
            // (#47): collectFormData() treats getContent() as the truth
            // and writes it straight to the database. Answer with the
            // queued content instead, so a save in the window is a
            // no-op rewrite rather than data loss. A genuinely emptied
            // editor still reads empty: the user cannot empty one they
            // have not interacted with, and by then `init` has fired.
            const html = this._queuedHtml();
            console.log(
                '[RichEditor] getContent called before init, answering with '
                + 'queued content, length:', html.length);
            return { delta: null, html: html, pending: true };
        }

        const html = this.editor.getContent();
        console.log('[RichEditor] getContent returning HTML length:', html.length);
        if (html.includes('<table')) {
            console.log('[RichEditor] getContent: content contains a table');
        }

        return {
            delta: null,  // TinyMCE doesn't use Delta format
            html: html
        };
    }

    /**
     * Set the editor content
     * @param {Object|string} content - HTML string, or object with html property, or legacy Quill Delta
     */
    setContent(content) {
        console.log('[RichEditor] setContent called, isInitialized:', this.isInitialized);

        // If editor isn't ready yet, queue the content for later
        if (!this.isInitialized) {
            console.log('[RichEditor] Editor not ready, queuing content for later');
            this._pendingContent = content;
            return;
        }

        this._setContentInternal(content);
    }

    /**
     * Normalise any accepted content shape to an HTML string.
     *
     * Accepts the same inputs as {@link setContent}: a raw HTML string,
     * an object with an ``html`` property, a legacy Quill Delta (either
     * bare ``{ops}`` or wrapped as ``{delta: {ops}}``), or null/undefined
     * meaning "empty". Returns ``null`` — distinct from the empty string —
     * for a shape it does not recognise, so callers can tell "no content"
     * from "unusable content".
     *
     * @param {Object|string|null} content
     * @returns {string|null} HTML, or null if the shape is unrecognised
     */
    _contentToHtml(content) {
        if (typeof content === 'string') {
            return content;
        }
        if (content === null || content === undefined) {
            return '';
        }
        if (content.html) {
            return content.html;
        }
        if (content.ops) {
            // Legacy Quill Delta format - no html sibling to fall back on.
            return this._convertDeltaToHtml(content);
        }
        if (content.delta && content.delta.ops) {
            return this._convertDeltaToHtml(content.delta);
        }
        return null;
    }

    /**
     * The content this editor is holding but has not mounted yet.
     *
     * Between construction and TinyMCE's ``init`` event the editor owns
     * content it cannot answer questions about: whatever ``setContent()``
     * queued, or the ``initialContent`` the constructor was given. This
     * returns that HTML so {@link getContent} and {@link isEmpty} can tell
     * the truth during the window instead of reporting an empty editor.
     *
     * @returns {string} HTML (empty string when nothing is queued)
     */
    _queuedHtml() {
        const queued = this._pendingContent !== null
            ? this._pendingContent
            : this.initialContent;
        if (queued === null || queued === undefined) return '';
        return this._contentToHtml(queued) || '';
    }

    /**
     * Internal method to actually set content (called when editor is ready)
     * @param {Object|string} content - HTML string, or object with html property, or legacy Quill Delta
     */
    _setContentInternal(content) {
        if (!this.editor) {
            console.warn('[RichEditor] _setContentInternal called but editor is null');
            return;
        }

        console.log('[RichEditor] _setContentInternal called with:', typeof content);

        const htmlContent = this._contentToHtml(content);
        if (htmlContent === null) {
            console.warn('[RichEditor] _setContentInternal received unexpected content type:', content);
            return;
        }

        // Log if content contains a table for debugging
        if (htmlContent.includes('<table')) {
            console.log('[RichEditor] Content contains a table');
        }

        // Set the content
        console.log('[RichEditor] Calling editor.setContent with HTML length:', htmlContent.length);
        this.editor.setContent(htmlContent);
        this._resetUndoBaseline();

        // Verify the content was set and retry if tables were lost
        setTimeout(() => {
            const actualContent = this.editor.getContent();
            console.log('[RichEditor] Content verification - set length:', htmlContent.length, 'actual length:', actualContent.length);

            if (htmlContent.includes('<table') && !actualContent.includes('<table')) {
                console.error('[RichEditor] WARNING: Table was in input but not in output! Retrying...');
                // Try setting content again with a small delay
                setTimeout(() => {
                    console.log('[RichEditor] Retry: Setting content again');
                    this.editor.setContent(htmlContent);

                    // Final verification
                    setTimeout(() => {
                        const retryContent = this.editor.getContent();
                        if (retryContent.includes('<table')) {
                            console.log('[RichEditor] Retry successful: table is now present');
                        } else {
                            console.error('[RichEditor] Retry failed: table still missing after retry');
                            console.error('[RichEditor] Input HTML:', htmlContent.substring(0, 500));
                            console.error('[RichEditor] Output HTML:', retryContent.substring(0, 500));
                        }
                    }, 100);
                }, 100);
            }
        }, 100);
    }

    /**
     * Convert a simple Quill Delta to HTML (basic fallback)
     * @param {Object} delta - Quill Delta object with ops array
     * @returns {string} HTML string
     */
    _convertDeltaToHtml(delta) {
        if (!delta || !delta.ops) {
            return '';
        }

        let html = '';
        let currentParagraph = '';

        for (const op of delta.ops) {
            if (typeof op.insert === 'string') {
                // Text insert
                let text = op.insert;

                // Handle newlines
                if (text.includes('\n')) {
                    const parts = text.split('\n');
                    for (let i = 0; i < parts.length; i++) {
                        currentParagraph += WimiEscape.html(parts[i]);
                        if (i < parts.length - 1) {
                            // End of paragraph
                            if (currentParagraph.trim()) {
                                html += '<p>' + currentParagraph + '</p>';
                            } else {
                                html += '<p><br></p>';
                            }
                            currentParagraph = '';
                        }
                    }
                } else {
                    // Apply formatting if present
                    let formatted = WimiEscape.html(text);
                    if (op.attributes) {
                        if (op.attributes.bold) formatted = '<strong>' + formatted + '</strong>';
                        if (op.attributes.italic) formatted = '<em>' + formatted + '</em>';
                        if (op.attributes.underline) formatted = '<u>' + formatted + '</u>';
                        if (op.attributes.strike) formatted = '<s>' + formatted + '</s>';
                        if (op.attributes.link) formatted = '<a href="' + WimiEscape.html(op.attributes.link) + '">' + formatted + '</a>';
                    }
                    currentParagraph += formatted;
                }
            } else if (typeof op.insert === 'object') {
                // Embedded content (image, formula, etc.)
                if (op.insert.formula) {
                    // Math formula
                    const formula = op.insert.formula;
                    let mathHtml = '<span class="math-tex" data-formula="' + WimiEscape.html(formula) + '">';
                    if (typeof katex !== 'undefined') {
                        try {
                            const container = document.createElement('span');
                            katex.render(formula, container, { throwOnError: false });
                            mathHtml += container.innerHTML;
                        } catch (e) {
                            mathHtml += WimiEscape.html(formula);
                        }
                    } else {
                        mathHtml += WimiEscape.html(formula);
                    }
                    mathHtml += '</span>';
                    currentParagraph += mathHtml;
                } else if (op.insert.image) {
                    // Image
                    currentParagraph += '<img src="' + WimiEscape.html(op.insert.image) + '" alt="">';
                }
            }
        }

        // Flush remaining paragraph
        if (currentParagraph.trim()) {
            html += '<p>' + currentParagraph + '</p>';
        }

        return html || '<p><br></p>';
    }


    /**
     * Emptiness test for a raw HTML string.
     *
     * Used only for content TinyMCE has not mounted yet — once it has,
     * {@link isEmpty} asks the editor for its text, which is more
     * accurate. Mirrors that check: text-empty still counts as
     * non-empty when the markup carries an image, a math span or a
     * table.
     *
     * @param {string} html
     * @returns {boolean}
     */
    _isHtmlEmpty(html) {
        if (!html) return true;
        const hasEmbeds = html.includes('<img')
            || html.includes('math-tex')
            || html.includes('<table');
        if (hasEmbeds) return false;
        const text = html
            .replace(/<[^>]*>/g, '')
            .replace(/&nbsp;/g, ' ')
            .trim();
        return text.length === 0;
    }

    /**
     * Check if the editor is empty
     * @returns {boolean} True if editor has no meaningful content
     */
    isEmpty() {
        if (!this.editor || !this.isInitialized) {
            // Same reasoning as getContent(): before `init` the queued
            // content is the editor's real content. Reporting "empty"
            // here is what made validateForm() flag a complete entry as
            // a draft (#32, papered over with the onReady hook the init
            // handler fires) and what made applyAutofillData() overwrite
            // queued content with an autofill source's.
            return this._isHtmlEmpty(this._queuedHtml());
        }

        const content = this.editor.getContent({ format: 'text' }).trim();
        if (content.length === 0) {
            // Also check for embedded content (images, math, etc.)
            const html = this.editor.getContent();
            const hasImages = html.includes('<img');
            const hasMath = html.includes('math-tex');
            const hasTables = html.includes('<table');
            return !hasImages && !hasMath && !hasTables;
        }

        return false;
    }

    /**
     * Focus the editor
     */
    focus() {
        if (this.editor) {
            this.editor.focus();
        }
    }

    /**
     * Disable the editor (read-only mode)
     */
    disable() {
        if (this.editor) {
            this.editor.mode.set('readonly');
            this.container.classList.add('rich-editor-disabled');
        }
    }

    /**
     * Enable the editor
     */
    enable() {
        if (this.editor) {
            this.editor.mode.set('design');
            this.container.classList.remove('rich-editor-disabled');
        }
    }

    /**
     * Get the underlying TinyMCE instance
     * @returns {Object} The TinyMCE editor instance
     */
    getEditor() {
        return this.editor;
    }

    /**
     * Alias for getEditor (backward compatibility with Quill-based version)
     * @returns {Object} The editor instance
     * @deprecated Use getEditor() instead
     */
    getQuill() {
        console.warn('[RichEditor] getQuill() is deprecated. Use getEditor() instead.');
        return this.editor;
    }

    /**
     * Make content the app has just put in the editor its undo baseline.
     *
     * TinyMCE compares the editor with its last undo level when a navigation
     * key is released and, finding them different, adds a level and fires
     * `change`. Content set from code adds no level of its own, so the first
     * PageDown or arrow key after the entry form loads an entry reported the
     * loaded text as the student's edit and marked the entry dirty (#1030:
     * Alt+PageDown from inside an editor, released after the next entry had
     * loaded). It also meant Undo could put the previous entry's text back.
     */
    _resetUndoBaseline() {
        const undo = this.editor && this.editor.undoManager;
        if (!undo) return;
        undo.clear();
        undo.add();
    }

    /**
     * Clear all content
     */
    clear() {
        if (this.editor && this.isInitialized) {
            this.editor.setContent('');
            this._resetUndoBaseline();
        } else {
            // Queue empty content if not initialized yet
            this._pendingContent = '';
        }
    }

    /**
     * Remember where the caret is, for text that will arrive seconds later.
     *
     * The student's model of dictation is "I put the cursor here and started
     * talking" (#59, §3.5). By the time whisper.cpp has finished they may
     * have clicked elsewhere, or into the other field, so the insertion
     * point is captured when recording STARTS and restored when the
     * transcript lands.
     *
     * A type-2 non-intrusive bookmark is the one TinyMCE documents as
     * surviving intervening content changes, which is exactly the condition
     * here: the student may well keep typing while they wait.
     *
     * @param {Object} [options]
     * @param {boolean} [options.atEnd] move to the end of the document
     *     first. Pass this when the editor has never been focused: TinyMCE's
     *     default selection is the START of the document, so inserting there
     *     would PREPEND the transcript to whatever is already written.
     * @returns {Object|null} an opaque bookmark, or null if there is no
     *     editor to take one from.
     */
    captureInsertionPoint(options = {}) {
        if (!this.editor || !this.isInitialized) return null;
        try {
            if (options.atEnd) {
                this.editor.selection.select(this.editor.getBody(), true);
                this.editor.selection.collapse(false);
            }
            return this.editor.selection.getBookmark(2, true);
        } catch (e) {
            console.warn('[RichEditor] could not capture an insertion point', e);
            return null;
        }
    }

    /**
     * Put dictated text in at the insertion point (#59, §3.5).
     *
     * **Throws if the editor is not mounted, and never queues.**
     * `setContent()` stashes into `_pendingContent` when `!isInitialized`,
     * and `clear()` queues a `''` that the `init` handler flushes over it --
     * so a transcript parked in that queue would be destroyed by the next
     * `clear()` with no toast and no console error. That queue IS #114's
     * mechanism. The assertion should never fire: the mic buttons live
     * inside `.entry-page`, which ships `inert` and is released only by
     * `markEntryFormReady()`, which does not run until both editors report
     * `isInitialized`. If it does fire, the gate is broken and that is the
     * bug to fix -- not this.
     *
     * Insert, never replace and never append-to-end: the student may speak,
     * then type, then speak again, and a dictation control that clobbers
     * what is already written is hostile. `insertContent` adds an undo
     * level, so Ctrl+Z removes a transcript they did not want.
     *
     * @param {string} text the transcript, as plain text.
     * @param {Object} [bookmark] from {@link captureInsertionPoint}.
     * @returns {boolean} true once the text is in.
     */
    insertTranscript(text, bookmark = null) {
        if (!this.editor || !this.isInitialized) {
            throw new Error(
                'RichEditor.insertTranscript called before the editor was '
                + 'initialized; refusing to queue the transcript because '
                + 'clear() would destroy it (#59, #114)');
        }
        const body = String(text == null ? '' : text).trim();
        if (!body) return false;

        this.editor.focus();
        if (bookmark) {
            try {
                this.editor.selection.moveToBookmark(bookmark);
            } catch (e) {
                // A bookmark into content that has since been restructured
                // can fail to resolve. The caret is then wherever TinyMCE
                // left it, which is a placement problem and not a data one.
                console.warn('[RichEditor] the insertion point could not be '
                    + 'restored; inserting at the current caret', e);
            }
        }

        // Spacing is not a detail: without it the transcript welds onto the
        // word beside it. Both sides, because the caret is not always at the
        // end -- the whole point of inserting at the caret is that it may be
        // mid-sentence. Scoped to the caret's own block, so the start of a
        // fresh paragraph does not get a leading space it does not need.
        let leading = '';
        let trailing = '';
        try {
            const rng = this.editor.selection.getRng();
            const dom = this.editor.dom;
            const block = dom.getParent(rng.startContainer, dom.isBlock)
                || this.editor.getBody();

            const before = dom.createRng();
            before.setStart(block, 0);
            before.setEnd(rng.startContainer, rng.startOffset);
            const textBefore = before.toString();
            if (textBefore.length > 0 && !/\s$/.test(textBefore)) leading = ' ';

            const after = dom.createRng();
            after.setStart(rng.endContainer, rng.endOffset);
            after.setEnd(block, block.childNodes.length);
            const textAfter = after.toString();
            if (textAfter.length > 0 && !/^\s/.test(textAfter)) trailing = ' ';
        } catch (e) {
            console.warn('[RichEditor] could not inspect the text around the '
                + 'insertion point; inserting without added spacing', e);
        }

        this.editor.insertContent(leading + WimiEscape.html(body) + trailing);
        return true;
    }

    /**
     * Destroy the editor and clean up
     */
    destroy() {
        if (this._themeObserver) {
            this._themeObserver.disconnect();
            this._themeObserver = null;
        }
        if (this.editor) {
            this.editor.destroy();
            this.editor = null;
        }
        this.container.innerHTML = '';
        this.container.classList.remove('rich-editor-wrapper');
        this.isInitialized = false;
    }
}

// Export for use in other modules
window.RichEditor = RichEditor;
