/**
 * Media Upload Component for WIMI
 * Handles image upload via paste, drag-drop, and file picker
 * 
 * Phase 4 Stage 5
 */

class MediaUpload {
    /**
     * Create a MediaUpload component
     * @param {HTMLElement} container - Container element for the component
     * @param {Object} options - Configuration options
     * @param {number} options.entryId - Question entry ID
     * @param {number} options.examContextId - Exam context ID for image browser
     * @param {Function} options.onUpload - Callback when media is uploaded
     * @param {Function} options.onDelete - Callback when media is deleted
     * @param {Function} options.onError - Callback for errors
     */
    constructor(container, options = {}) {
        this.container = container;
        this.entryId = options.entryId || null;
        this.examContextId = options.examContextId || null;
        this.onUpload = options.onUpload || (() => {});
        this.onDelete = options.onDelete || (() => {});
        this.onError = options.onError || ((err) => console.error(err));
        this.onSubjectAssigned = options.onSubjectAssigned || null;
        // #1153 Wave 2: an image bubble's Undo took an image off the entry.
        this.onAssistantUndo = options.onAssistantUndo || null;

        this.mediaItems = [];
        this.isUploading = false;
        this.imageBrowser = null;

        // Dimension support
        this.isMultiDimensional = false;
        this.dimensions = [];

        // Subject assignment support
        this.entrySubjects = []; // Subjects assigned to the current entry
        this.currentSubjectAssignmentMedia = null; // Media item being assigned
        this.subjectAssignmentCallback = null; // Callback after assignment

        this.init();
    }
    
    /**
     * Initialize the component
     */
    init() {
        this.render();
        this.setupEventListeners();
        this.checkMultiDimensional();
    }

    /**
     * Check if exam uses multi-dimensional system and load dimensions
     */
    async checkMultiDimensional() {
        if (!this.examContextId || !window.api) return;

        try {
            const result = await window.api.examUsesDimensions(this.examContextId);
            this.isMultiDimensional = result?.uses_dimensions || false;

            if (this.isMultiDimensional) {
                const dimensions = await window.api.getDimensions(this.examContextId);
                this.dimensions = dimensions || [];
                // Re-render thumbnails if we have media loaded
                if (this.mediaItems.length > 0) {
                    this.renderThumbnails();
                }
            }
        } catch (error) {
            console.error('Failed to check multi-dimensional status:', error);
        }
    }
    
    /**
     * Render the component HTML
     */
    render() {
        this.container.innerHTML = `
            <div class="media-upload-component">
                <div class="media-dropzone" id="media-dropzone" data-testid="entry-form-media-dropzone">
                    <div class="dropzone-content">
                        <span class="dropzone-icon">📎</span>
                        <span class="dropzone-text">
                            Drop images here, paste (Ctrl+V), or
                            <button type="button" class="btn-link" id="media-browse-btn" data-testid="entry-form-media-browse-button">browse files</button>
                        </span>
                        <input type="file" id="media-file-input" multiple accept="image/*" hidden>
                        <button type="button" class="btn btn-sm btn-secondary" id="media-browse-existing-btn" style="margin-top: 8px;" data-testid="entry-form-media-browse-existing-button">
                            🔍 Browse Existing Images
                        </button>
                    </div>
                    <div class="dropzone-uploading" style="display: none;">
                        <span class="spinner"></span>
                        <span>Uploading...</span>
                    </div>
                </div>

                <div class="media-grid" id="media-grid"></div>

                <div class="media-actions" id="media-actions" style="display: none;">
                    <button type="button" class="btn btn-ghost btn-sm" id="media-sort-btn" data-testid="entry-form-media-sort-button">
                        ↕ Sort by Name
                    </button>
                </div>
            </div>

            <!-- Full-size image modal -->
            <div class="media-modal" id="media-modal" style="display: none;" data-testid="entry-form-media-modal">
                <div class="media-modal-backdrop"></div>
                <!-- No visible title: the dialog IS the image. -->
                <div class="media-modal-content" data-modal-surface role="dialog"
                     aria-modal="true" aria-label="Image viewer">
                    <button type="button" class="media-modal-close" id="media-modal-close" data-testid="entry-form-media-modal-close-button" aria-label="Close image viewer">×</button>
                    <img id="media-modal-image" src="" alt="Full size image">
                    <div class="media-modal-caption" id="media-modal-caption" data-testid="entry-form-media-modal-caption"></div>
                    <button type="button" class="btn btn-secondary btn-sm media-modal-caption-btn" id="media-modal-caption-btn"
                            data-testid="entry-form-media-modal-caption-button">Edit caption</button>
                </div>
            </div>

            <!-- Caption modal (#1031). One caption per image, shared by every
                 entry the image is on; the shared line says how many. -->
            <div class="media-rename-modal media-caption-modal" id="media-caption-modal" style="display: none;" data-testid="entry-form-media-caption-modal">
                <div class="media-modal-backdrop"></div>
                <div class="media-rename-content" data-modal-surface role="dialog"
                     aria-modal="true" aria-labelledby="media-caption-title">
                    <h2 id="media-caption-title">Edit caption</h2>
                    <label class="media-caption-label" for="media-caption-input">Caption, shown under the image and read out as its description</label>
                    <textarea id="media-caption-input" class="form-input media-caption-input" rows="3" maxlength="1000"
                              data-testid="entry-form-media-caption-input"></textarea>
                    <p class="media-caption-shared" id="media-caption-shared" data-testid="entry-form-media-caption-shared" hidden></p>
                    <p class="media-caption-error" id="media-caption-error" role="alert" data-testid="entry-form-media-caption-error" hidden></p>
                    <div class="media-rename-actions">
                        <button type="button" class="btn btn-secondary btn-sm" id="media-caption-cancel" data-testid="entry-form-media-caption-cancel-button">Cancel</button>
                        <button type="button" class="btn btn-primary btn-sm" id="media-caption-save" data-testid="entry-form-media-caption-save-button">Save</button>
                    </div>
                </div>
            </div>

            <!-- Rename modal -->
            <div class="media-rename-modal" id="media-rename-modal" style="display: none;" data-testid="entry-form-media-rename-modal">
                <div class="media-modal-backdrop"></div>
                <div class="media-rename-content" data-modal-surface role="dialog"
                     aria-modal="true" aria-labelledby="media-rename-title">
                    <h2 id="media-rename-title">Rename Image</h2>
                    <input type="text" id="media-rename-input" class="form-input" placeholder="Enter new name" data-testid="entry-form-media-rename-input">
                    <div class="media-rename-actions">
                        <button type="button" class="btn btn-secondary btn-sm" id="media-rename-cancel" data-testid="entry-form-media-rename-cancel-button">Cancel</button>
                        <button type="button" class="btn btn-primary btn-sm" id="media-rename-save" data-testid="entry-form-media-rename-save-button">Save</button>
                    </div>
                </div>
            </div>
            
            <!-- Delete confirmation modal -->
            <div class="media-delete-modal" id="media-delete-modal" style="display: none;" data-testid="entry-form-media-delete-modal">
                <div class="media-modal-backdrop"></div>
                <div class="media-delete-content" data-modal-surface role="dialog"
                     aria-modal="true" aria-labelledby="media-delete-title">
                    <h2 id="media-delete-title">Remove Image</h2>
                    <p class="media-delete-filename" id="media-delete-filename"></p>
                    <p>How would you like to remove this image?</p>
                    <div class="media-delete-options">
                        <button type="button" class="btn btn-secondary btn-block" id="media-delete-unassign" data-testid="entry-form-media-delete-unassign-button">
                            <span class="btn-icon">🔗</span>
                            <span class="btn-text">
                                <strong>Remove from Entry</strong>
                                <small>Image stays in database for reuse</small>
                            </span>
                        </button>
                        <button type="button" class="btn btn-danger btn-block" id="media-delete-permanent" data-testid="entry-form-media-delete-permanent-button">
                            <span class="btn-icon">🗑️</span>
                            <span class="btn-text">
                                <strong>Delete Permanently</strong>
                                <small>Cannot be undone</small>
                            </span>
                        </button>
                    </div>
                    <div class="media-delete-actions">
                        <button type="button" class="btn btn-ghost btn-sm" id="media-delete-cancel" data-testid="entry-form-media-delete-cancel-button">Cancel</button>
                    </div>
                </div>
            </div>

            <!-- Subject Assignment Modal -->
            <div class="media-subject-modal" id="media-subject-modal" style="display: none;" data-testid="entry-form-media-subject-modal">
                <div class="media-modal-backdrop"></div>
                <div class="media-subject-content" data-modal-surface role="dialog"
                     aria-modal="true" aria-labelledby="media-subject-title">
                    <h2 id="media-subject-title">Assign Subjects to Image</h2>
                    <div class="media-subject-preview" id="media-subject-preview"></div>
                    <p class="media-subject-hint">Select which subjects this image relates to:</p>
                    <div class="media-subject-list" id="media-subject-list"></div>
                    <div class="media-subject-actions">
                        <button type="button" class="btn btn-secondary btn-sm" id="media-subject-cancel" data-testid="entry-form-media-subject-cancel-button">
                            Cancel
                        </button>
                        <button type="button" class="btn btn-primary btn-sm" id="media-subject-save" disabled data-testid="entry-form-media-subject-save-button">
                            Save Assignment
                        </button>
                    </div>
                </div>
            </div>
        `;
        
        // Cache DOM elements
        this.dropzone = this.container.querySelector('#media-dropzone');
        this.dropzoneContent = this.container.querySelector('.dropzone-content');
        this.dropzoneUploading = this.container.querySelector('.dropzone-uploading');
        this.fileInput = this.container.querySelector('#media-file-input');
        this.browseBtn = this.container.querySelector('#media-browse-btn');
        this.grid = this.container.querySelector('#media-grid');
        this.actionsBar = this.container.querySelector('#media-actions');
        this.sortBtn = this.container.querySelector('#media-sort-btn');
        
        // Modals
        this.fullModal = this.container.querySelector('#media-modal');
        this.fullModalImage = this.container.querySelector('#media-modal-image');
        this.fullModalCaption = this.container.querySelector('#media-modal-caption');
        this.renameModal = this.container.querySelector('#media-rename-modal');
        this.renameInput = this.container.querySelector('#media-rename-input');
        this.captionModal = this.container.querySelector('#media-caption-modal');
        this.captionInput = this.container.querySelector('#media-caption-input');
        this.captionShared = this.container.querySelector('#media-caption-shared');
        this.captionError = this.container.querySelector('#media-caption-error');
        this.fullModalCaptionBtn = this.container.querySelector('#media-modal-caption-btn');
        this.deleteModal = this.container.querySelector('#media-delete-modal');
        this.subjectModal = this.container.querySelector('#media-subject-modal');
        this.subjectPreview = this.container.querySelector('#media-subject-preview');
        this.subjectList = this.container.querySelector('#media-subject-list');
        this.subjectSaveBtn = this.container.querySelector('#media-subject-save');
        this.subjectCancelBtn = this.container.querySelector('#media-subject-cancel');
    }
    
    /**
     * Set up event listeners
     */
    setupEventListeners() {
        // Browse button (file picker)
        this.browseBtn.addEventListener('click', () => this.fileInput.click());

        // Browse existing images button
        const browseExistingBtn = this.container.querySelector('#media-browse-existing-btn');
        if (browseExistingBtn) {
            browseExistingBtn.addEventListener('click', () => this.openImageBrowser());
        }

        // File input change
        this.fileInput.addEventListener('change', (e) => {
            this.handleFiles(e.target.files);
            this.fileInput.value = ''; // Reset for same file selection
        });

        // Drag and drop
        this.dropzone.addEventListener('dragover', (e) => {
            e.preventDefault();
            e.stopPropagation();
            this.dropzone.classList.add('dragover');
        });

        this.dropzone.addEventListener('dragleave', (e) => {
            e.preventDefault();
            e.stopPropagation();
            this.dropzone.classList.remove('dragover');
        });

        this.dropzone.addEventListener('drop', (e) => {
            e.preventDefault();
            e.stopPropagation();
            this.dropzone.classList.remove('dragover');

            const files = e.dataTransfer.files;
            if (files.length > 0) {
                this.handleFiles(files);
            }
        });

        // Paste handler (attached to document for global paste)
        this.pasteHandler = (e) => this.handlePaste(e);
        document.addEventListener('paste', this.pasteHandler);

        // Sort button
        this.sortBtn.addEventListener('click', () => this.sortByName());
        
        // Modal close handlers
        this.container.querySelector('#media-modal-close').addEventListener('click', () => this.closeFullModal());
        this.container.querySelector('.media-modal-backdrop').addEventListener('click', () => this.closeFullModal());
        
        // Rename modal handlers
        this.container.querySelector('#media-rename-cancel').addEventListener('click', () => this.closeRenameModal());
        this.container.querySelector('#media-rename-save').addEventListener('click', () => this.saveRename());
        this.renameInput.addEventListener('keydown', (e) => {
            if (e.key === 'Enter') this.saveRename();
            if (e.key === 'Escape') this.closeRenameModal();
        });
        
        // Caption modal handlers (#1031)
        this.container.querySelector('#media-caption-cancel').addEventListener('click', () => this.closeCaptionModal());
        this.container.querySelector('#media-caption-save').addEventListener('click', () => this.saveCaption());
        this.captionModal.querySelector('.media-modal-backdrop').addEventListener('click', () => this.closeCaptionModal());
        this.captionInput.addEventListener('keydown', (e) => {
            // Enter saves; Shift+Enter is a new line, as in a chat box.
            if (e.key === 'Enter' && !e.shiftKey) {
                e.preventDefault();
                this.saveCaption();
            }
        });
        this.fullModalCaptionBtn.addEventListener('click', () => {
            if (this.fullModalItem) this.showCaptionModal(this.fullModalItem, this.fullModalCaptionBtn);
        });

        // Delete modal handlers
        this.container.querySelector('#media-delete-cancel').addEventListener('click', () => this.closeDeleteModal());
        this.container.querySelector('#media-delete-unassign').addEventListener('click', () => this.confirmRemoveFromEntry());
        this.container.querySelector('#media-delete-permanent').addEventListener('click', () => this.confirmDeletePermanent());

        // Subject assignment modal handlers
        this.subjectSaveBtn.addEventListener('click', () => this.saveSubjectAssignment());
        this.subjectCancelBtn.addEventListener('click', () => this.closeSubjectAssignmentModal());

        // Escape key to close modals
        document.addEventListener('keydown', (e) => {
            if (e.key === 'Escape') {
                // The caption dialog opens over the viewer: Escape closes
                // only the caption dialog, and the viewer stays.
                if (this.captionModal && this.captionModal.style.display !== 'none') {
                    this.closeCaptionModal();
                    return;
                }
                this.closeFullModal();
                this.closeRenameModal();
                this.closeDeleteModal();
                this.closeSubjectAssignmentModal();
            }
        });
    }
    
    /**
     * Handle paste event
     */
    handlePaste(e) {
        // Only handle if this component's container is visible
        if (!this.container.offsetParent) return;
        
        const items = e.clipboardData?.items;
        if (!items) return;
        
        const imageFiles = [];
        for (const item of items) {
            if (item.type.startsWith('image/')) {
                const file = item.getAsFile();
                if (file) {
                    imageFiles.push(file);
                }
            }
        }
        
        if (imageFiles.length > 0) {
            e.preventDefault();
            this.handleFiles(imageFiles);
        }
    }
    
    /**
     * Handle files from any source (paste, drop, picker)
     */
    async handleFiles(files) {
        if (!this.entryId) {
            this.onError('Please save the entry first before adding images.');
            return;
        }
        
        const validFiles = Array.from(files).filter(file => {
            if (!file.type.startsWith('image/')) {
                this.onError(`${file.name} is not an image file.`);
                return false;
            }
            return true;
        });
        
        if (validFiles.length === 0) return;
        
        this.setUploading(true);
        
        for (const file of validFiles) {
            try {
                await this.uploadFile(file);
            } catch (error) {
                this.onError(`Failed to upload ${file.name}: ${error.message}`);
            }
        }
        
        this.setUploading(false);
    }
    
    /**
     * Upload a single file
     */
    async uploadFile(file) {
        return new Promise((resolve, reject) => {
            const reader = new FileReader();
            
            reader.onload = async (e) => {
                const base64Data = e.target.result;
                
                try {
                    const result = await this.callApi('addQuestionMedia', 
                        this.entryId, 
                        base64Data, 
                        file.name, 
                        file.type
                    );
                    
                    if (result.success) {
                        this.mediaItems.push(result.data);
                        this.renderThumbnails();
                        this.onUpload(result.data);

                        // Show subject assignment modal if entry has subjects
                        if (this.entrySubjects.length > 0) {
                            this.showSubjectAssignmentModal(result.data);
                        }

                        resolve(result.data);
                    } else {
                        reject(new Error(result.error || 'Upload failed'));
                    }
                } catch (error) {
                    reject(error);
                }
            };
            
            reader.onerror = () => reject(new Error('Failed to read file'));
            reader.readAsDataURL(file);
        });
    }
    
    /**
     * Call API method
     * The WIMIApi methods already handle parsing and throw on error
     */
    async callApi(method, ...args) {
        if (!window.api) {
            throw new Error('API not initialized');
        }
        
        if (typeof window.api[method] !== 'function') {
            throw new Error(`API method ${method} not available`);
        }
        
        try {
            const data = await window.api[method](...args);
            return { success: true, data: data };
        } catch (error) {
            console.error(`[MediaUpload] ${method} failed:`, error);
            return { success: false, error: error.message };
        }
    }
    
    /**
     * Set uploading state
     */
    setUploading(isUploading) {
        this.isUploading = isUploading;
        this.dropzoneContent.style.display = isUploading ? 'none' : 'flex';
        this.dropzoneUploading.style.display = isUploading ? 'flex' : 'none';
    }
    
    /**
     * Set the entry ID (when entry is created/loaded)
     */
    setEntryId(entryId) {
        this.entryId = entryId;
    }

    /**
     * Set the exam context ID (for image browser and dimension support)
     */
    setExamContextId(examContextId) {
        const changed = this.examContextId !== examContextId;
        this.examContextId = examContextId;
        if (changed) {
            this.checkMultiDimensional();
        }
    }

    /**
     * Open the image browser to select existing images
     */
    openImageBrowser() {
        if (!window.ImageBrowser) {
            this.onError('Image browser component not available');
            return;
        }

        this.imageBrowser = new window.ImageBrowser({
            onSelect: (mediaItem) => this.handleExistingImageSelected(mediaItem),
            onClose: () => {
                this.imageBrowser = null;
            }
        });

        this.imageBrowser.open();
    }

    /**
     * Handle selection of an existing image from the browser
     */
    async handleExistingImageSelected(mediaItem) {
        // Check if this image is already attached
        const alreadyAttached = this.mediaItems.some(m => m.id === mediaItem.id);
        if (alreadyAttached) {
            this.onError('This image is already attached to this entry');
            return;
        }

        // Persist the junction link if entry is already saved
        if (this.entryId) {
            try {
                await window.api.attachMediaToEntry(mediaItem.id, this.entryId);
            } catch (err) {
                console.error('Failed to attach media to entry:', err);
            }
        }

        // Add to local list and render
        this.mediaItems.push(mediaItem);
        this.renderThumbnails();
        this.onUpload(mediaItem);

        // Show subject assignment modal if entry has subjects
        if (this.entrySubjects.length > 0) {
            this.showSubjectAssignmentModal(mediaItem);
        }
    }

    /**
     * Load media for an entry
     */
    async loadMedia(entryId) {
        this.entryId = entryId;
        this.mediaItems = [];
        this.loadedIds = new Set();
        
        if (!entryId) {
            this.renderThumbnails();
            return true;
        }
        
        try {
            const result = await this.callApi('getQuestionMedia', entryId);
            if (result.success) {
                this.mediaItems = result.data || [];
                // What the database said this entry carries, so a redraw
                // can tell an image that has left the entry from one the
                // page holds that was never saved (#1153 Wave 2).
                this.loadedIds = new Set(this.mediaItems.map(m => m.id));
                this.renderThumbnails();
                return true;
            }
        } catch (error) {
            console.error('Failed to load media:', error);
        }
        return false;
    }

    /**
     * Read this entry's images again and redraw the grid, keeping any image
     * the page holds that was never saved to the entry (#1153 Wave 2). An
     * assistant's image is saved the moment it is added, so it is not part
     * of the form's unsaved state, and this redraw discards nothing the
     * student did: an image they uploaded or attached is in the database
     * and comes back from it, and one the page offered but never saved
     * (the subject's related images, `applyImageAutoPopulation`) is kept.
     * On a failed read the grid is left as it was.
     */
    async reloadKeepingUnsaved() {
        const before = this.mediaItems.slice();
        const loaded = this.loadedIds || new Set();
        const held = before.filter(m => !loaded.has(m.id));
        const loadedBefore = new Set(loaded);
        if (!(await this.loadMedia(this.entryId))) {
            this.mediaItems = before;
            this.loadedIds = loadedBefore;
            this.renderThumbnails();
            return false;
        }
        const have = new Set(this.mediaItems.map(m => m.id));
        const unsaved = held.filter(m => !have.has(m.id));
        if (unsaved.length) {
            this.mediaItems = this.mediaItems.concat(unsaved);
            this.renderThumbnails();
        }
        return true;
    }
    
    /**
     * Render thumbnail grid
     */
    renderThumbnails() {
        this.grid.innerHTML = '';

        if (this.mediaItems.length === 0) {
            this.actionsBar.style.display = 'none';
            return;
        }

        this.actionsBar.style.display = 'flex';

        this.mediaItems.forEach((item, index) => {
            const thumb = document.createElement('div');
            const isUnassigned = !item.linked_subject_ids || item.linked_subject_ids.length === 0;
            thumb.className = 'media-thumbnail' + (isUnassigned ? ' unassigned' : '');
            thumb.style.cssText = 'position: relative;';
            thumb.dataset.mediaId = item.id;
            // #1153 Wave 2: the image's place on THIS entry, which an
            // assistant's add or attach marks.
            if (item.mapping_id != null) thumb.dataset.mappingId = item.mapping_id;
            thumb.dataset.index = index;
            thumb.dataset.testid = `entry-form-media-thumbnail-${item.id}`;

            // Build dimension selector HTML if multi-dimensional
            const dimensionSelectorHtml = this.isMultiDimensional && this.dimensions.length > 0
                ? `<div class="thumbnail-dimension" style="margin-top: 4px;">
                       <select class="dimension-select" data-media-id="${item.id}"
                               style="width: 100%; padding: 2px 4px; font-size: var(--font-size-xs); border: 1px solid var(--border-color); border-radius: 4px; background: var(--bg-primary); color: var(--text-primary);">
                           <option value="">No dimension</option>
                           ${this.dimensions.map(d =>
                               `<option value="${WimiEscape.attr(d.id)}" ${item.dimension_id === d.id ? 'selected' : ''}>${WimiEscape.html(d.name)}</option>`
                           ).join('')}
                       </select>
                   </div>`
                : '';

            // Build subject chips HTML
            const subjectChipsHtml = this.buildSubjectChipsHtml(item);

            const fileName = item.user_filename || item.original_filename;
            // #1031: the caption is the alt text; set as a property below.
            const thumbnailHtml = `
                <div class="thumbnail-image-container">
                    <img src="${WimiEscape.attr(item.thumbnail_url)}" alt=""
                         style="max-width: 100%; max-height: 100%; object-fit: contain;"
                         loading="lazy" draggable="false">
                </div>
                <div class="thumbnail-info">
                    <span class="thumbnail-name" title="${WimiEscape.attr(fileName)}">
                        ${WimiEscape.html(this.truncateFilename(fileName))}
                    </span>
                    ${subjectChipsHtml}
                    ${dimensionSelectorHtml}
                </div>
                <div class="thumbnail-actions">
                    <button type="button" class="thumb-action-btn thumb-subjects" title="Edit Subjects"
                            aria-label="Edit Subjects"
                            data-testid="entry-form-media-thumbnail-${item.id}-subjects-button">
                        <svg width="14" height="14" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2">
                            <path d="M4 7h16M4 12h16M4 17h10"/>
                        </svg>
                    </button>
                    <button type="button" class="thumb-action-btn thumb-view" title="View full size"
                            aria-label="View full size"
                            data-testid="entry-form-media-thumbnail-${item.id}-fullscreen-button">
                        <svg width="14" height="14" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2">
                            <circle cx="12" cy="12" r="3"/>
                            <path d="M2 12s3-7 10-7 10 7 10 7-3 7-10 7-10-7-10-7z"/>
                        </svg>
                    </button>
                    <button type="button" class="thumb-action-btn thumb-caption" title="Edit caption"
                            aria-label="Edit caption"
                            data-testid="entry-form-media-thumbnail-${item.id}-caption-button">
                        <svg width="14" height="14" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" aria-hidden="true">
                            <path d="M4 6h16M4 11h16M4 16h9"/>
                            <path d="M17 15l3 3-3 3"/>
                        </svg>
                    </button>
                    <button type="button" class="thumb-action-btn thumb-rename" title="Rename"
                            aria-label="Rename"
                            data-testid="entry-form-media-thumbnail-${item.id}-rename-button">
                        <svg width="14" height="14" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2">
                            <path d="M17 3a2.828 2.828 0 1 1 4 4L7.5 20.5 2 22l1.5-5.5L17 3z"/>
                        </svg>
                    </button>
                    <button type="button" class="thumb-action-btn thumb-delete" title="Delete"
                            aria-label="Delete"
                            data-testid="entry-form-media-thumbnail-${item.id}-delete-button"
                            data-tour-anchor="entry-form-media-thumbnail-delete">
                        <svg width="14" height="14" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2">
                            <polyline points="3 6 5 6 21 6"/>
                            <path d="M19 6v14a2 2 0 0 1-2 2H7a2 2 0 0 1-2-2V6m3 0V4a2 2 0 0 1 2-2h4a2 2 0 0 1 2 2v2"/>
                        </svg>
                    </button>
                </div>
            `;
            thumb.innerHTML = thumbnailHtml;

            // #1031: the caption is the image's alt text and a line under
            // its name, both as text (never markup).
            thumb.querySelector('.thumbnail-image-container img').alt =
                WimiMediaCaption.altText(item);
            const captionLine = WimiMediaCaption.captionElement(item, {
                className: 'thumbnail-caption',
                testid: `entry-form-media-thumbnail-${item.id}-caption`,
            });
            if (captionLine) thumb.querySelector('.thumbnail-name').after(captionLine);

            // Click on image to view full size
            thumb.querySelector('.thumbnail-image-container').addEventListener('click', () => {
                this.showFullModal(item);
            });

            // Action buttons
            thumb.querySelector('.thumb-view').addEventListener('click', (e) => {
                e.stopPropagation();
                this.showFullModal(item);
            });

            thumb.querySelector('.thumb-caption').addEventListener('click', (e) => {
                e.stopPropagation();
                this.showCaptionModal(item, e.currentTarget);
            });

            thumb.querySelector('.thumb-rename').addEventListener('click', (e) => {
                e.stopPropagation();
                this.showRenameModal(item);
            });

            thumb.querySelector('.thumb-delete').addEventListener('click', (e) => {
                e.stopPropagation();
                this.showDeleteModal(item);
            });

            // Edit subjects button
            thumb.querySelector('.thumb-subjects').addEventListener('click', (e) => {
                e.stopPropagation();
                this.showSubjectAssignmentModal(item);
            });

            // Dimension selector change handler
            const dimensionSelect = thumb.querySelector('.dimension-select');
            if (dimensionSelect) {
                dimensionSelect.addEventListener('change', (e) => {
                    e.stopPropagation();
                    const mediaId = parseInt(e.target.dataset.mediaId);
                    const dimensionId = e.target.value ? parseInt(e.target.value) : 0;
                    this.updateMediaDimension(mediaId, dimensionId);
                });
            }

            this.grid.appendChild(thumb);
        });
        this.drawImageMarks();
    }

    /**
     * The assistant's bubbles on this entry's images (#1117 Wave 4, #1153
     * Wave 2). Two kinds, each with its own key prefix so neither redraw
     * removes the other's:
     *
     * - `media-image-mark-<mapping>`: an image the assistant added to or put
     *   on THIS entry (media.add, media.attach), marked on the image's place
     *   on the entry (`entry_media`, the mapping row), never on the image
     *   itself, which other entries share. Drawn on the thumbnail, under
     *   its name, until the student edits that image here.
     * - `media-caption-mark-<media>`: a caption the assistant wrote
     *   (media.set_caption), under the caption line. The caption is the
     *   image's, shared by every entry it is on, so this mark is too.
     */
    async drawImageMarks() {
        if (typeof AssistantMark === 'undefined' || !this.grid) return;
        const token = (this._imageMarksToken = (this._imageMarksToken || 0) + 1);
        const mappingIds = this.mediaItems.map(m => m.mapping_id).filter(id => id != null);
        const [captionMarks, placeMarks] = await Promise.all([
            AssistantMark.fetchMarks('media', this.mediaItems.map(m => m.id)),
            AssistantMark.fetchMarks('entry_media', mappingIds)
        ]);
        if (token !== this._imageMarksToken) return;
        AssistantMark.unmountAll(this.grid, 'media-image-mark-');
        AssistantMark.byTarget(placeMarks).forEach((list, mappingId) => {
            const mark = AssistantMark.newest(list);
            const thumb = this.grid.querySelector(`.media-thumbnail[data-mapping-id="${mappingId}"]`);
            const anchor = thumb && thumb.querySelector('.thumbnail-info');
            if (!mark || !anchor) return;
            AssistantMark.mount(anchor, mark, {
                key: `media-image-mark-${mappingId}`,
                where: 'append',
                fieldLabel: 'this image',
                confirm: AssistantMark.confirmFor(mark),
                onUndone: (result) => { this.afterImageUndo(result); },
                onRefused: () => {}
            });
        });
        this.drawCaptionMarks(captionMarks);
    }

    /** The caption bubbles, from marks `drawImageMarks` already read. */
    drawCaptionMarks(marks) {
        AssistantMark.unmountAll(this.grid, 'media-caption-mark-');
        AssistantMark.byTarget(marks).forEach((list, mediaId) => {
            const mark = AssistantMark.newest(list);
            const thumb = this.grid.querySelector(`.media-thumbnail[data-media-id="${mediaId}"]`);
            if (!mark || !thumb) return;
            const anchor = thumb.querySelector('.thumbnail-caption') || thumb.querySelector('.thumbnail-name');
            if (!anchor) return;
            AssistantMark.mount(anchor, mark, {
                key: `media-caption-mark-${mediaId}`,
                where: 'after',
                fieldLabel: 'the caption',
                onUndone: () => { this.loadMedia(this.entryId); },
                onRefused: () => {}
            });
        });
    }

    /**
     * After an image bubble's Undo worked: show the grid as it is now and
     * tell the page, whose own copy of the images (the entry form's
     * `formData.media`) follows the grid.
     */
    async afterImageUndo(result) {
        await this.reloadKeepingUnsaved();
        if (typeof this.onAssistantUndo === 'function') this.onAssistantUndo(result);
    }

    /**
     * The student edited one of this entry's images (renamed it, wrote its
     * caption, chose its subjects or dimension, or took it off): the
     * assistant's bubble on it goes, and its mark is cleared in the store
     * (#1117 decision 3). An image with no such mark costs one write.
     */
    async imageEdited(item) {
        if (!item || item.mapping_id == null || typeof AssistantMark === 'undefined') return;
        AssistantMark.unmount(`media-image-mark-${item.mapping_id}`, this.grid);
        await AssistantMark.edited('entry_media', item.mapping_id);
    }

    /**
     * Build subject chips HTML for a media item
     */
    buildSubjectChipsHtml(mediaItem) {
        const linkedIds = mediaItem.linked_subject_ids || [];
        if (linkedIds.length === 0) {
            return '<div class="thumbnail-subjects" style="margin-top: 4px;"><span style="font-size: var(--font-size-xs); color: var(--color-error);">No subjects assigned</span></div>';
        }

        // Look up subject names from entrySubjects
        const chips = linkedIds.map(id => {
            const subject = this.entrySubjects.find(s => s.id === id);
            const name = subject ? subject.name : `Subject #${id}`;
            return `<span class="thumbnail-subject-chip" title="${WimiEscape.attr(name)}">${WimiEscape.html(this.truncateFilename(name, 12))}</span>`;
        });

        return `<div class="thumbnail-subjects">${chips.join('')}</div>`;
    }

    /**
     * Update dimension assignment for a media item
     */
    async updateMediaDimension(mediaId, dimensionId) {
        try {
            const result = await this.callApi('updateMediaDimension', mediaId, dimensionId);
            if (result.success) {
                // Update local media item
                const item = this.mediaItems.find(m => m.id === mediaId);
                if (item) {
                    item.dimension_id = dimensionId || null;
                    await this.imageEdited(item);
                }
            } else {
                this.onError(result.error || 'Failed to update dimension');
            }
        } catch (error) {
            this.onError('Failed to update dimension: ' + error.message);
        }
    }
    
    /**
     * Truncate filename for display
     */
    truncateFilename(filename, maxLength = 15) {
        if (!filename) return 'Untitled';
        if (filename.length <= maxLength) return filename;
        
        const ext = filename.includes('.') ? filename.slice(filename.lastIndexOf('.')) : '';
        const name = filename.slice(0, filename.length - ext.length);
        const truncatedName = name.slice(0, maxLength - ext.length - 3) + '...';
        
        return truncatedName + ext;
    }
    
    /**
     * Show full-size image modal
     */
    showFullModal(item) {
        this.fullModalItem = item;
        this.fullModalImage.src = item.full_url;
        this.renderFullModalCaption();
        this.fullModal.style.display = 'flex';
        document.body.style.overflow = 'hidden';
    }

    /**
     * The viewer's line under the image (#1031): the caption when there is
     * one, else the file name as before. The image's alt is the same rule.
     */
    renderFullModalCaption() {
        const item = this.fullModalItem;
        if (!item) return;
        this.fullModalImage.alt = WimiMediaCaption.altText(item);
        this.fullModalCaption.textContent =
            WimiMediaCaption.caption(item) || item.user_filename || item.original_filename || '';
        this.fullModalCaption.classList.toggle('has-caption', !!WimiMediaCaption.caption(item));
    }
    
    /**
     * Close full-size modal
     */
    closeFullModal() {
        this.fullModalItem = null;
        this.fullModal.style.display = 'none';
        this.fullModalImage.src = '';
        document.body.style.overflow = '';
    }
    
    /**
     * Show rename modal
     */
    showRenameModal(item) {
        this.currentRenameItem = item;
        
        // Get name without extension
        const filename = item.user_filename || item.original_filename || '';
        const ext = filename.includes('.') ? filename.slice(filename.lastIndexOf('.')) : '';
        const name = filename.slice(0, filename.length - ext.length);
        
        this.renameInput.value = name;
        this.renameModal.style.display = 'flex';
        
        setTimeout(() => {
            this.renameInput.focus();
            this.renameInput.select();
        }, 50);
    }
    
    /**
     * Close rename modal
     */
    closeRenameModal() {
        this.renameModal.style.display = 'none';
        this.currentRenameItem = null;
        this.renameInput.value = '';
    }
    
    /**
     * Save renamed file
     */
    async saveRename() {
        if (!this.currentRenameItem) return;
        
        const newName = this.renameInput.value.trim();
        if (!newName) {
            this.onError('Please enter a name');
            return;
        }
        
        // Preserve original extension
        const originalFilename = this.currentRenameItem.original_filename || '';
        const ext = originalFilename.includes('.') ? originalFilename.slice(originalFilename.lastIndexOf('.')) : '';
        const fullNewName = newName + ext;
        
        try {
            const result = await this.callApi('renameMedia', this.currentRenameItem.id, fullNewName);
            
            if (result.success) {
                // Update local data
                const item = this.mediaItems.find(m => m.id === this.currentRenameItem.id);
                if (item) {
                    item.user_filename = result.data.user_filename;
                    await this.imageEdited(item);
                }
                this.renderThumbnails();
                this.closeRenameModal();
            } else {
                this.onError(result.error || 'Failed to rename');
            }
        } catch (error) {
            this.onError('Failed to rename: ' + error.message);
        }
    }
    
    /**
     * The caption dialog (#1031). One caption per image: it shows on every
     * entry the image is on, so when that is more than one the dialog says
     * how many before the student saves. A blank caption clears it.
     *
     * @param {object} item - the image
     * @param {HTMLElement} [opener] - where focus goes back to on close
     */
    showCaptionModal(item, opener) {
        this.currentCaptionItem = item;
        this.captionOpener = opener || document.activeElement;
        this.captionOpenerTestid = this.captionOpener && this.captionOpener.dataset
            ? (this.captionOpener.dataset.testid || this.captionOpener.getAttribute('data-testid'))
            : null;
        this.captionInput.value = item.caption || '';
        const shared = WimiMediaCaption.sharedLine(item.entry_count);
        this.captionShared.textContent = shared;
        this.captionShared.hidden = !shared;
        this.captionError.textContent = '';
        this.captionError.hidden = true;
        this.captionModal.style.display = 'flex';
        setTimeout(() => this.captionInput.focus(), 50);
    }

    closeCaptionModal() {
        if (!this.captionModal || this.captionModal.style.display === 'none') return;
        this.captionModal.style.display = 'none';
        this.currentCaptionItem = null;
        this.captionInput.value = '';
        // Focus goes back to what opened the dialog -- or, when a save
        // redrew the thumbnails, to that button's replacement.
        let target = this.captionOpener;
        if ((!target || !target.isConnected) && this.captionOpenerTestid) {
            target = this.container.querySelector(`[data-testid="${this.captionOpenerTestid}"]`);
        }
        this.captionOpener = null;
        this.captionOpenerTestid = null;
        if (target && target.isConnected && typeof target.focus === 'function') target.focus();
    }

    async saveCaption() {
        const item = this.currentCaptionItem;
        if (!item) return;
        const result = await this.callApi('updateMediaCaption', item.id, this.captionInput.value);
        if (!result.success) {
            this.captionError.textContent = result.error || 'The caption was not saved.';
            this.captionError.hidden = false;
            return;
        }
        const data = result.data || {};
        const caption = data.caption == null ? null : data.caption;
        // The student wrote this caption (#1117 decision 3).
        if (typeof AssistantMark !== 'undefined') {
            await AssistantMark.edited('media', item.id, 'caption');
        }
        await this.imageEdited(this.mediaItems.find(m => m.id === item.id) || item);
        // The same image may be listed more than once in this component's
        // state; every copy takes the new caption.
        this.mediaItems.filter(m => m.id === item.id).forEach(m => {
            m.caption = caption;
            if (data.entry_count != null) m.entry_count = data.entry_count;
        });
        item.caption = caption;
        if (this.fullModalItem && this.fullModalItem.id === item.id) {
            this.fullModalItem.caption = caption;
            this.renderFullModalCaption();
        }
        this.renderThumbnails();
        this.closeCaptionModal();
    }

    /**
     * Show delete confirmation modal
     */
    showDeleteModal(item) {
        this.currentDeleteItem = item;

        // Show the filename in the modal
        const filenameEl = this.container.querySelector('#media-delete-filename');
        if (filenameEl) {
            filenameEl.textContent = item.user_filename || item.original_filename || 'Untitled';
        }

        this.deleteModal.style.display = 'flex';
    }
    
    /**
     * Close delete modal
     */
    closeDeleteModal() {
        this.deleteModal.style.display = 'none';
        this.currentDeleteItem = null;
    }
    
    /**
     * Remove image from entry only (keeps file in database for reuse)
     */
    async confirmRemoveFromEntry() {
        if (!this.currentDeleteItem) return;

        try {
            // SCOPED TO THIS ENTRY (#460). The older `removeMediaFromEntry`
            // slot takes a media id and nothing else, and its query is
            // `UPDATE entry_media_mapping SET is_active = 0 WHERE media_id = ?`
            // -- no entry predicate -- so pressing "Remove from Entry" on an
            // image used by several entries removed it from ALL of them, while
            // the hint beside the button promised it stayed available for
            // reuse. `detachMediaFromEntry` takes the entry id and was already
            // written, exposed on the bridge and wrapped in `api/media.js`;
            // nothing had ever called it.
            //
            // With no entry id there is nothing to detach from: media is only
            // mapped to an entry once that entry exists (see the attach call in
            // `attachPendingMedia`), so a pending image is removed locally and
            // never reached the database in the first place.
            let result = { success: true };
            if (this.entryId) {
                result = await this.callApi(
                    'detachMediaFromEntry', this.currentDeleteItem.id, this.entryId
                );
            }

            if (result.success) {
                // Remove from local array
                const removedItem = this.currentDeleteItem;
                await this.imageEdited(removedItem);
                this.mediaItems = this.mediaItems.filter(m => m.id !== this.currentDeleteItem.id);
                this.renderThumbnails();
                this.onDelete(removedItem);
                this.closeDeleteModal();
            } else {
                this.onError(result.error || 'Failed to remove from entry');
            }
        } catch (error) {
            this.onError('Failed to remove: ' + error.message);
        }
    }

    /**
     * Permanently delete image (removes from database and disk)
     */
    async confirmDeletePermanent() {
        if (!this.currentDeleteItem) return;

        try {
            const result = await this.callApi('deleteMedia', this.entryId, this.currentDeleteItem.id);

            if (result.success) {
                // Remove from local array
                const deletedItem = this.currentDeleteItem;
                await this.imageEdited(deletedItem);
                this.mediaItems = this.mediaItems.filter(m => m.id !== this.currentDeleteItem.id);
                this.renderThumbnails();
                this.onDelete(deletedItem);
                this.closeDeleteModal();
            } else {
                this.onError(result.error || 'Failed to delete');
            }
        } catch (error) {
            this.onError('Failed to delete: ' + error.message);
        }
    }

    /**
     * Set the entry's assigned subjects (called from question_entry.js when subjects change)
     * @param {Array} subjects - Array of subject objects with id, name, path, dimension_id
     */
    setEntrySubjects(subjects) {
        this.entrySubjects = subjects || [];
    }

    /**
     * Show subject assignment modal for a media item
     * @param {Object} mediaItem - The media item to assign subjects to
     * @param {Function} onSave - Callback when assignment is saved
     */
    showSubjectAssignmentModal(mediaItem, onSave = null) {
        if (!mediaItem) return;

        this.currentSubjectAssignmentMedia = mediaItem;
        this.subjectAssignmentCallback = onSave;

        // Show image preview
        // Built from nodes: the file name is the student's, and there is
        // nothing else in this preview worth a template (#548).
        const previewName = mediaItem.user_filename || mediaItem.original_filename || '';
        const previewImg = document.createElement('img');
        previewImg.src = mediaItem.thumbnail_url || '';
        previewImg.alt = previewName;
        previewImg.style.cssText = 'max-width: 150px; max-height: 100px; object-fit: contain; border-radius: 4px;';
        const previewCaption = document.createElement('span');
        previewCaption.style.cssText = 'margin-top: 4px; font-size: 0.75rem; color: var(--text-muted);';
        previewCaption.textContent = previewName;
        this.subjectPreview.replaceChildren(previewImg, previewCaption);

        // Group subjects by dimension
        const subjectsByDimension = this.groupSubjectsByDimension(this.entrySubjects);
        const currentLinkedIds = mediaItem.linked_subject_ids || [];

        // Build checkbox list
        let listHtml = '';

        if (Object.keys(subjectsByDimension).length === 0) {
            listHtml = `
                <div class="media-subject-empty">
                    <p>No subjects assigned to this entry yet.</p>
                    <p>Please assign subjects to the entry first, then return to assign them to images.</p>
                </div>
            `;
            this.subjectSaveBtn.disabled = true;
        } else {
            for (const [dimensionName, subjects] of Object.entries(subjectsByDimension)) {
                listHtml += `<div class="media-subject-dimension">
                    <div class="media-subject-dimension-header">${WimiEscape.html(dimensionName)}</div>
                    <div class="media-subject-checkboxes">`;

                for (const subject of subjects) {
                    const isChecked = currentLinkedIds.includes(subject.id);
                    listHtml += `
                        <label class="media-subject-checkbox">
                            <input type="checkbox" value="${WimiEscape.attr(subject.id)}" ${isChecked ? 'checked' : ''}>
                            <span class="media-subject-name">${WimiEscape.html(subject.name)}</span>
                        </label>
                    `;
                }

                listHtml += `</div></div>`;
            }
        }

        this.subjectList.innerHTML = listHtml;

        // Add change listeners to checkboxes
        this.subjectList.querySelectorAll('input[type="checkbox"]').forEach(cb => {
            cb.addEventListener('change', () => this.updateSubjectSaveButton());
        });

        // --- Additional subjects section ---
        // Identify subjects in linked_subject_ids that are NOT entry subjects
        const entrySubjectIds = this.entrySubjects.map(s => s.id);
        const additionalLinkedIds = currentLinkedIds.filter(id => !entrySubjectIds.includes(id));

        // Build additional subjects from EntryState.subjects (full hierarchy)
        const additionalSubjects = [];
        if (additionalLinkedIds.length > 0 && typeof EntryState !== 'undefined') {
            for (const id of additionalLinkedIds) {
                const found = EntryState.subjects.find(s => s.id === id);
                additionalSubjects.push(found || { id, name: `Unknown Subject (ID: ${id})` });
            }
        }

        // Remove previously inserted search elements (divider, label, widget container)
        if (this._searchDivider) this._searchDivider.remove();
        if (this._searchLabel) this._searchLabel.remove();
        if (this._searchWidgetContainer) this._searchWidgetContainer.remove();

        // Add divider + search widget container
        this._searchDivider = document.createElement('div');
        this._searchDivider.style.cssText = 'border-top: 1px solid var(--border-color, #e5e7eb); margin: 16px 0 12px 0;';

        this._searchLabel = document.createElement('div');
        this._searchLabel.className = 'media-subject-hint';
        this._searchLabel.textContent = 'Search for additional subjects:';

        this._searchWidgetContainer = document.createElement('div');
        this._searchWidgetContainer.className = 'media-subject-search-widget';

        this.subjectList.parentNode.insertBefore(this._searchDivider, this.subjectList.nextSibling);
        this._searchDivider.after(this._searchLabel);
        this._searchLabel.after(this._searchWidgetContainer);

        // Destroy previous widget if any
        if (this._subjectSearchWidget) {
            this._subjectSearchWidget.destroy();
        }

        // Create widget - exclude entry subjects (already shown as checkboxes)
        const excludeIds = [...entrySubjectIds];
        this._subjectSearchWidget = new SubjectSearchSelect(this._searchWidgetContainer, {
            fuzzySearch: window.fuzzySearch,
            excludeIds: excludeIds,
            placeholder: 'Search for additional subjects...',
            onSubjectAdded: () => this.updateSubjectSaveButton(),
            onSubjectRemoved: () => this.updateSubjectSaveButton()
        });

        // Set pre-existing additional subjects
        if (additionalSubjects.length > 0) {
            this._subjectSearchWidget.setSelectedSubjects(additionalSubjects);
        }

        // Update save button state
        this.updateSubjectSaveButton();

        // Show modal
        this.subjectModal.style.display = 'flex';
    }

    /**
     * Group subjects by their dimension name
     */
    groupSubjectsByDimension(subjects) {
        const grouped = {};

        for (const subject of subjects) {
            // Find dimension name
            let dimensionName = 'General';
            if (subject.dimension_id && this.dimensions.length > 0) {
                const dim = this.dimensions.find(d => d.id === subject.dimension_id);
                if (dim) dimensionName = dim.name;
            }

            if (!grouped[dimensionName]) {
                grouped[dimensionName] = [];
            }
            grouped[dimensionName].push(subject);
        }

        return grouped;
    }

    /**
     * Update save button enabled state based on checkbox selection
     */
    updateSubjectSaveButton() {
        const checkedCount = this.subjectList.querySelectorAll('input[type="checkbox"]:checked').length;
        const searchCount = this._subjectSearchWidget ? this._subjectSearchWidget.getSelectedSubjects().length : 0;
        this.subjectSaveBtn.disabled = (checkedCount + searchCount) === 0;
    }

    /**
     * Get selected subject IDs from modal
     */
    getSelectedSubjectIds() {
        const checked = this.subjectList.querySelectorAll('input[type="checkbox"]:checked');
        const checkboxIds = Array.from(checked).map(cb => parseInt(cb.value));

        // Also include subjects from search widget
        const searchIds = this._subjectSearchWidget ? this._subjectSearchWidget.getSelectedIds() : [];

        return [...new Set([...checkboxIds, ...searchIds])];
    }

    /**
     * Save subject assignment
     */
    async saveSubjectAssignment() {
        if (!this.currentSubjectAssignmentMedia) return;

        const selectedIds = this.getSelectedSubjectIds();

        if (selectedIds.length === 0) {
            this.onError('Please select at least one subject');
            return;
        }

        try {
            // Note: api.updateMediaLinkedSubjects handles JSON.stringify internally
            const result = await this.callApi('updateMediaLinkedSubjects',
                this.currentSubjectAssignmentMedia.id,
                selectedIds
            );

            if (result.success) {
                // Update local media item
                const item = this.mediaItems.find(m => m.id === this.currentSubjectAssignmentMedia.id);
                if (item) {
                    item.linked_subject_ids = selectedIds;
                    await this.imageEdited(item);
                }

                // Re-render thumbnails
                this.renderThumbnails();

                // Call callback if provided
                if (this.subjectAssignmentCallback) {
                    this.subjectAssignmentCallback(this.currentSubjectAssignmentMedia, selectedIds);
                }

                // Notify parent that subject assignment changed
                if (this.onSubjectAssigned) {
                    this.onSubjectAssigned(this.currentSubjectAssignmentMedia, selectedIds);
                }

                // Close modal
                this.closeSubjectAssignmentModal();
            } else {
                this.onError(result.error || 'Failed to save subject assignment');
            }
        } catch (error) {
            this.onError('Failed to save: ' + error.message);
        }
    }

    /**
     * Close subject assignment modal
     */
    closeSubjectAssignmentModal() {
        this.subjectModal.style.display = 'none';
        this.currentSubjectAssignmentMedia = null;
        this.subjectAssignmentCallback = null;
        if (this._subjectSearchWidget) {
            this._subjectSearchWidget.destroy();
            this._subjectSearchWidget = null;
        }
    }

    /**
     * Check if any media items are missing subject assignments
     */
    hasUnassignedMedia() {
        return this.mediaItems.some(m => !m.linked_subject_ids || m.linked_subject_ids.length === 0);
    }

    /**
     * Get list of unassigned media items
     */
    getUnassignedMedia() {
        return this.mediaItems.filter(m => !m.linked_subject_ids || m.linked_subject_ids.length === 0);
    }

    /**
     * Sort media by filename
     */
    async sortByName() {
        if (this.mediaItems.length < 2) return;
        
        // Sort locally
        this.mediaItems.sort((a, b) => {
            const nameA = (a.user_filename || a.original_filename || '').toLowerCase();
            const nameB = (b.user_filename || b.original_filename || '').toLowerCase();
            return nameA.localeCompare(nameB);
        });
        
        // Update order in database
        const orderedIds = this.mediaItems.map(m => m.id);
        
        try {
            // Note: api.reorderMedia already handles JSON.stringify
            await this.callApi('reorderMedia', this.entryId, orderedIds);
            this.renderThumbnails();
        } catch (error) {
            this.onError('Failed to save order: ' + error.message);
        }
    }
    
    /**
     * Get current media items
     */
    getMediaItems() {
        return this.mediaItems;
    }
    
    /**
     * Clear all media (for new entry)
     */
    clear() {
        this.entryId = null;
        this.mediaItems = [];
        this.renderThumbnails();
    }
    
    /**
     * Destroy the component
     */
    destroy() {
        document.removeEventListener('paste', this.pasteHandler);
        this.container.innerHTML = '';
    }
}

// Export for use in question_entry.js
window.MediaUpload = MediaUpload;
