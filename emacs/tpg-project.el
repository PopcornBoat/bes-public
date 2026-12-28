;; -*- lexical-binding: t; -*-
(require 'json)
(require 'seq)
(require 'subr-x)
(require 'transient)

(defvar tpg-project-repository
  (locate-dominating-file (or load-file-name default-directory) "scripts/bes_project.py")
  "Checkout that runs the project commands.")
(defvar tpg-project-directory nil "Open BES project directory.")

(defun tpg-project-path (path)
  "Translate PATH to a path on the trainer's execution host."
  (cond
   ((file-remote-p path)
    (unless (equal (file-remote-p path) (file-remote-p tpg-project-repository))
      (user-error "Open the project from an Emacs session connected to its checkout"))
    (file-local-name path))
   ((file-remote-p tpg-project-repository)
    (user-error "The project and its BES checkout must be on the same host"))
   ((and (eq system-type 'windows-nt) (string-match-p "\\`[[:alpha:]]:" path))
    (with-temp-buffer
      (unless (zerop (process-file "wsl.exe" nil t nil "--exec" "wslpath" "-a" "-u" path))
        (user-error "WSL could not translate %s" path))
      (string-trim (buffer-string))))
   (t path)))

(defun tpg-project-command (arguments)
  (unless tpg-project-repository
    (user-error "Configure tpg-project-repository first"))
  (append (if (and (eq system-type 'windows-nt) (not (file-remote-p tpg-project-repository)))
              '("wsl.exe" "--exec") nil)
          (list "python3" "-B" (tpg-project-path
                               (expand-file-name "scripts/bes_project.py" tpg-project-repository)))
          arguments))

(defun tpg-project-call (&rest arguments)
  (let* ((command (tpg-project-command arguments))
         (default-directory tpg-project-repository))
    (with-temp-buffer
      (let* ((status (apply #'process-file (car command) nil '(t t) nil (cdr command)))
             (output (string-trim (buffer-string))))
        (unless (eq status 0) (user-error "%s" output))
        output))))

(defun tpg-project-launch (&rest arguments)
  (let* ((command (tpg-project-command arguments))
         (buffer (generate-new-buffer "*BES project run*"))
         (default-directory tpg-project-repository))
    (make-process
     :name "bes-project" :buffer buffer :stderr buffer :command command
     :connection-type 'pipe :noquery t :file-handler (and (file-remote-p default-directory) t)
     :sentinel (lambda (process event)
                 (when (memq (process-status process) '(exit signal))
                   (message "BES project %s See %s" (string-trim event) (buffer-name buffer))
                   (unless (zerop (process-exit-status process)) (display-buffer buffer)))))
    (display-buffer buffer)))

(defun tpg-project-current-path ()
  (unless tpg-project-directory (user-error "Create or open a BES project first"))
  (tpg-project-path tpg-project-directory))

(defun tpg-project-json ()
  (tpg-project-current-path)
  (with-temp-buffer
    (insert-file-contents (expand-file-name "project.json" tpg-project-directory))
    (json-parse-buffer :false-object nil)))

(defun tpg-project-read-agent (&optional include-archived)
  (let ((agents (gethash "agents" (tpg-project-json))) choices)
    (maphash (lambda (key entry)
               (when (or include-archived (not (gethash "archived" entry)))
                 (push (cons (format "%s (%s)" (gethash "name" entry) key) key) choices)))
             agents)
    (unless choices (user-error "Add an active agent first"))
    (cdr (assoc (completing-read "Agent: " choices nil t nil nil
                                 (and (= (length choices) 1) (caar choices)))
                choices))))

(defun tpg-project-read-directory (prompt directory)
  "Read an absolute directory without a prefilled minibuffer path."
  (let ((insert-default-directory nil))
    (file-name-as-directory
     (expand-file-name (read-directory-name prompt directory directory t)))))

(defun tpg-project-home ()
  (expand-file-name (concat (file-remote-p tpg-project-repository) "~/")))

(defun tpg-project-new ()
  (interactive)
  (let* ((root (tpg-project-read-directory "Project parent directory: " (tpg-project-home)))
         (name (read-string "Project name: "))
         (count (read-number "Number of agents: " 1))
         (arguments nil))
    (unless (and (integerp count) (> count 0))
      (user-error "Number of agents must be a positive integer"))
    (dotimes (index count)
      (setq arguments (append arguments
                              (list "--agent" (read-string (format "Agent %d name: " (1+ index)))))))
    (apply #'tpg-project-call "new" (tpg-project-path root) name arguments)
    (setq tpg-project-directory (expand-file-name name root))
    (bes-trainer)))

(defun tpg-project-open ()
  (interactive)
  (let ((directory (tpg-project-read-directory "Open BES project: "
                                              (or tpg-project-directory (tpg-project-home)))))
    (unless (file-readable-p (expand-file-name "project.json" directory))
      (user-error "Choose a project directory containing project.json"))
    (tpg-project-path directory)
    (setq tpg-project-directory directory)
    (bes-trainer)
    (tpg-project-results)))

(defun tpg-project-edit-agent ()
  (interactive)
  (let* ((project (tpg-project-current-path))
         (operation (completing-read "Agent operation: " '("add" "rename" "archive" "restore") nil t))
         (agent (unless (equal operation "add") (tpg-project-read-agent t)))
         (name (when (member operation '("add" "rename")) (read-string "Agent name: "))))
    (apply #'tpg-project-call "agent" project operation
           (append (when agent (list "--agent" agent)) (when name (list "--name" name))))
    (bes-trainer)))

(defun tpg-project-results ()
  (interactive)
  (let ((output (tpg-project-call "status" (tpg-project-current-path))))
    (with-current-buffer (get-buffer-create "*BES project results*")
      (let ((inhibit-read-only t))
        (erase-buffer)
        (insert output "\n"))
      (special-mode)
      (display-buffer (current-buffer)))))

(defun tpg-project-dashboard ()
  (interactive)
  (let* ((command (tpg-project-command (list "dashboard" (tpg-project-current-path))))
         (buffer (generate-new-buffer "*BES live dashboard*"))
         (default-directory tpg-project-repository)
         (remote (file-remote-p default-directory)))
    (make-process
     :name "bes-dashboard" :buffer buffer :command command :noquery t
     :connection-type 'pipe :file-handler (and remote t)
     :filter (lambda (process chunk)
               (with-current-buffer (process-buffer process)
                 (goto-char (point-max))
                 (insert chunk)
                 (unless (process-get process 'dashboard-url)
                   (goto-char (point-min))
                   (when (re-search-forward "^BES_DASHBOARD_URL \\(http://127\\.0\\.0\\.1:[0-9]+/\\)\r?$" nil t)
                     (let ((url (match-string 1)))
                       (process-put process 'dashboard-url url)
                       (if remote
                           (message "Forward the remote dashboard port with SSH. See %s" (buffer-name))
                         (browse-url url)))))))
     :sentinel (lambda (process event)
                 (when (memq (process-status process) '(exit signal))
                   (message "BES dashboard %s See %s" (string-trim event) (buffer-name buffer)))))
    (display-buffer buffer)))

(defun tpg-project-attach-dashboard-data ()
  (interactive)
  (let* ((project (tpg-project-current-path))
         (kind (completing-read "Attach to dashboard: " '("report" "evaluation") nil t))
         (directory (read-directory-name "Artifact directory: " nil nil t))
         (name (read-string "Dashboard label: " nil nil
                            (file-name-nondirectory (directory-file-name directory)))))
    (message "%s" (tpg-project-call "attach" project kind (tpg-project-path directory) "--name" name))))

(defun tpg-project-stop ()
  (interactive)
  (message "%s" (tpg-project-call "stop" (tpg-project-current-path))))

(defun tpg-project-save ()
  (interactive)
  (message "%s" (tpg-project-call "save" (tpg-project-current-path))))

(defun tpg-project-resume ()
  (interactive)
  (let* ((project (tpg-project-current-path))
         (directory (expand-file-name "runs/" tpg-project-directory))
         choices)
    (dolist (stage '("offline" "dagger" "online"))
      (dolist (run (file-expand-wildcards (expand-file-name (concat stage "/*/state.json") directory) t))
        (with-temp-buffer
          (insert-file-contents run)
          (let ((state (json-parse-buffer)))
            (when (member (gethash "status" state) '("completed" "stopped" "failed"))
              (push (cons (format "%s  %s / %s" (gethash "id" state)
                                  (gethash "agent" state) stage)
                          (gethash "id" state)) choices))))))
    (unless choices (user-error "No saved training runs found"))
    (let ((run (cdr (assoc (completing-read "Warm-start from run: " choices nil t) choices)))
          (cpus (read-number "CPU budget (0 reuses the saved budget): " 0)))
      (apply #'tpg-project-launch "resume" project run
             (when (> cpus 0) (list "--cpus" (number-to-string cpus)))))))

(defun tpg-project-default-python ()
  (let ((configured (getenv "BES_PYTHON_VENV")))
    (if configured (concat (string-remove-suffix "/" configured) "/bin/python")
      (if (and (not (eq system-type 'windows-nt)) (not (file-remote-p tpg-project-repository)))
          (or (executable-find "python3") "/usr/bin/python3")
        "/usr/bin/python3"))))

(defun tpg-project-train (stage backend)
  (let* ((project (tpg-project-current-path))
         (agent (tpg-project-read-agent))
         (offline (equal stage "offline"))
         (custom (equal backend "custom"))
         (environment (unless offline
                        (if custom (read-string "Registered Gymnasium environment ID: ")
                          (completing-read
                           "Gymnasium environment ID: "
                           '("CartPole-v1" "MountainCar-v0" "Acrobot-v1" "LunarLander-v3")
                           nil nil nil nil "CartPole-v1"))))
         (cage2 (and environment (string-match-p "Cage2" environment)))
         (module (when custom (read-string "Python registration module: " nil nil
                                           (cond (cage2 "cage2_bridge")
                                                 ((string-match-p "Cage3" environment) "cage3_bridge")))))
         (interpreter (unless offline
                        (tpg-project-path (read-string "Python interpreter on training host: "
                                                       nil nil (tpg-project-default-python)))))
         (size (cond ((or cage2 offline) '(62 . 36))
                     ((equal environment "MountainCar-v0") '(2 . 3))
                     ((equal environment "Acrobot-v1") '(6 . 3))
                     ((equal environment "LunarLander-v3") '(8 . 4))
                     ((equal environment "CartPole-v1") '(4 . 2))
                     (t '(1 . 1))))
         (observations (read-number "TPG observation size: " (car size)))
         (actions (read-number "TPG action space size: " (cdr size)))
         (dataset (when offline
                    (tpg-project-path
                     (read-file-name "Offline training dataset: "
                                     (expand-file-name "datasets/" tpg-project-directory) nil t))))
         (checkpoint (when (y-or-n-p "Warm-start from an existing checkpoint? ")
                       (tpg-project-path
                        (read-file-name "Checkpoint: "
                                        (expand-file-name "checkpoints/" tpg-project-directory) nil t))))
         (resources (json-parse-string (tpg-project-call "resources")))
         (maximum (gethash "maximum" resources))
         (cpus (if (< maximum 1)
                   (user-error "The execution host cannot reserve two logical cores")
                 (read-number (format "CPU budget (maximum %d): " maximum)
                              (gethash "default" resources))))
         (islands (read-number "Number of islands: " 1))
         (explore (and cage2 (equal stage "online")
                       (completing-read "Action exploration (paired training only): "
                                        '("off" "control" "rank" "bid" "hybrid") nil t nil nil "off")))
         (probing (and explore (not (equal explore "off"))))
         (selection (and (equal stage "online")
                         (completing-read "Parent selection: "
                                          '("legacy" "adaptive" "adaptive-islands"
                                            "fixed" "fixed-islands" "control")
                                          nil t nil nil "legacy")))
         (ranked (and selection (not (equal selection "legacy"))))
         (audit (and ranked (y-or-n-p "Probe parent and child action changes? ")))
         (window (and (or ranked probing) (read-number "Feedback window (generations for parents, paired trials for actions): " 8)))
         (monitor (and ranked (not cage2)
                       (read-number "Gym paired monitor episodes (0 disables): " 8)))
         (migration (and (> islands 1) (y-or-n-p "Exchange individuals in a migration ring? ")))
         (generations (read-number "Generation limit (0 runs until stopped): " 0))
         (parameters (when (y-or-n-p "Use a JSON file to override training parameters? ")
                       (tpg-project-path (read-file-name "Parameter overrides: " nil nil t))))
         (probe-only (y-or-n-p "Run the startup check only? ")))
    (apply #'tpg-project-launch "train" project "--stage" stage "--agent" agent
           "--obs" (number-to-string observations) "--actions" (number-to-string actions)
           "--cpus" (number-to-string cpus) "--islands" (number-to-string islands)
           (append (when ranked
                     (message "Selection %s, %d island(s), window %d%s" selection islands window
                              (if (= islands 1) " (balanced)" ""))
                     (list "--parent-selection" selection))
                   (when probing (list "--action-exploration" explore))
                   (when window (list "--feedback-window" (number-to-string window)))
                   (when audit (list "--audit-offspring"))
                   (when monitor (list "--monitor-episodes" (number-to-string monitor)))
                   (when backend (list "--backend" backend))
                   (when environment (list "--environment" environment "--python" interpreter))
                   (when module (list "--module" module))
                   (when dataset (list "--dataset" dataset))
                   (when checkpoint (list "--checkpoint" checkpoint))
                   (when parameters (list "--parameters" parameters))
                   (when (> generations 0) (list "--generations" (number-to-string generations)))
                   (when migration '("--migration"))
                   (when probe-only '("--preflight-only"))))))

(defun tpg-project-offline () (interactive) (tpg-project-train "offline" nil))
(defun tpg-project-dagger () (interactive) (tpg-project-train "dagger" "custom"))
(defun tpg-project-gymnasium () (interactive) (tpg-project-train "online" "gymnasium"))
(defun tpg-project-custom () (interactive) (tpg-project-train "online" "custom"))
(defun tpg-project-lisp ()
  (interactive)
  (message "Lisp environment backend is reserved for future implementation."))

(defun tpg-project-assemble ()
  (interactive)
  (let ((project (tpg-project-current-path)))
    (apply #'tpg-project-launch
           "assemble" project (read-string "New bundle name: ")
           "--router" (tpg-project-path (read-file-name "Router checkpoint: " nil nil t))
           "--bline" (tpg-project-path (read-file-name "B-line checkpoint: " nil nil t))
           "--meander" (tpg-project-path (read-file-name "Meander checkpoint: " nil nil t))
           (when (y-or-n-p "Reuse a pinned runtime? ")
             (list "--template" (tpg-project-path
                                 (read-directory-name "Template bundle: " nil nil t)))))))

(defun tpg-project-tool (kind)
  (let* ((project (tpg-project-current-path))
         (intron (equal kind "intron"))
         (source (tpg-project-path
                  (if intron (read-file-name "Checkpoint: " nil nil t)
                    (read-directory-name "Frozen bundle: " nil nil t))))
         (plan-only (and (not intron) (y-or-n-p "Show the interaction plan only? ")))
         (interpreter (unless (or intron plan-only)
                        (tpg-project-path (read-string "Pinned CybORG interpreter: "
                                                       nil nil (tpg-project-default-python)))))
         (resources (json-parse-string (tpg-project-call "resources")))
         (cpus (read-number "CPU budget: " (gethash "default" resources)))
         (workers (if intron 1 (read-number "Parallel workers: " 1)))
         (options (unless intron
                    (split-string-and-unquote
                     (read-string "Additional tool options (e.g. --max-transitions=100000): ")))))
    (apply #'tpg-project-launch "tool" project kind source
           "--cpus" (number-to-string cpus) "--workers" (number-to-string workers)
           (append (when interpreter (list "--python" interpreter))
                   (when plan-only '("--plan-only"))
                   (mapcar (lambda (option) (concat "--tool-arg=" option)) options)))))

(defun tpg-project-extreme () (interactive) (tpg-project-tool "extreme"))
(defun tpg-project-intron () (interactive) (tpg-project-tool "intron"))
(defun tpg-project-empirical () (interactive) (tpg-project-tool "empirical"))

(transient-define-prefix tpg-project-online ()
  "Choose an online environment."
  ["Python environments"
   ("g" "Gymnasium built-in" tpg-project-gymnasium)
   ("c" "Custom Gymnasium bridge" tpg-project-custom)]
  ["Lisp environment"
   ("l" "Lisp Environment (reserved)" tpg-project-lisp)])

(transient-define-prefix tpg-project-prune ()
  "Prune a copy of the trained policy."
  ["Pruning"
   ("i" "Intron Pruning" tpg-project-intron)
   ("e" "Empirical Branch Pruning" tpg-project-empirical)])

(transient-define-prefix tpg-project-menu ()
  "Manage a multi-stage BES project."
  ["Project"
   ("n" "New training project" tpg-project-new)
   ("o" "Open existing project" tpg-project-open)
   ("v" "View training results" tpg-project-results)
   ("d" "Live training dashboard" tpg-project-dashboard)
   ("f" "Attach benchmark figures or evaluation" tpg-project-attach-dashboard-data)
   ("r" "Continue project (warm start)" tpg-project-resume)
   ("a" "Manage agents" tpg-project-edit-agent)]
  ["Training"
   ("1" "Offline" tpg-project-offline)
   ("2" "DAgger" tpg-project-dagger)
   ("3" "Online" tpg-project-online)
   ("b" "Assemble complete policy" tpg-project-assemble)
   ("4" "Extreme" tpg-project-extreme)
   ("5" "Prune" tpg-project-prune)
   ("s" "Save best checkpoints" tpg-project-save)
   ("x" "Stop and save" tpg-project-stop)])

(defun bes-trainer ()
  "Open the multi-stage TPG trainer welcome page."
  (interactive)
  (switch-to-buffer (get-buffer-create "*BES Trainer*"))
  (let ((inhibit-read-only t))
    (erase-buffer)
    (insert (propertize "Welcome to Multi-Stage TPG Trainer" 'face 'bold) "\n\n")
    (insert (if tpg-project-directory (format "Project  %s\n\n" tpg-project-directory)
              "Create a training project or open an existing project.\n\n"))
    (insert "1  Offline    Train from a recorded dataset\n"
            "2  DAgger     Train on teacher-labelled rollout states\n"
            "3  Online     Train from environment reward\n"
            "4  Extreme    Optimize a frozen bundle with official trials\n"
            "5  Prune      Remove inactive instructions or branches\n\n"
            "C-c C-c  Open project menu\n"))
  (special-mode)
  (local-set-key (kbd "C-c C-c") #'tpg-project-menu)
  (goto-char (point-min)))
