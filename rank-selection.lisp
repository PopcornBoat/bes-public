(in-package :cl-tpg)

;; A worker owns one state. No checkpoint objects or scores cross workers.
(defstruct rank-state
  directory mode role temperature lower upper window seed monitor budget audit arrivals
  (training (list 0)) (monitoring (list 0)) (bank nil) (first-temp nil)
  reference (ticks 0) (calibration nil) baseline (low-count 0) low warned
  (failures 0) improved ceiling (events nil) (seen (make-hash-table :test #'equal))
  (reason "initial") delta diversity proposal-distance (samples nil)
  (probe-cost 0) (sample-cost 0) protocol)
(defvar *rank-state* nil)

(defun configure-rank (options directory)
  (setf *rank-state*
        (when options
          (destructuring-bind (&key mode role seed window monitor budget audit) options
            (destructuring-bind (start lower upper)
                (ecase role
                  (:cold '(0.12d0 0.07d0 0.2d0))
                  (:balanced '(0.38d0 0.24d0 0.60d0))
                  (:hot '(1.25d0 0.72d0 2.4d0)))
              (make-rank-state :directory (uiop:ensure-directory-pathname directory)
                               :mode mode :role role :seed seed :window window
                               :audit audit :monitor monitor :budget budget :temperature start :lower lower :upper upper))))))

(defun rank-seeds (s domain count)
  ;; Environment RNG is independent of parent draws and observer activity.
  (let ((rng (sb-ext:seed-random-state
              (+ (* 4294967296 (rank-state-seed s)) (* 4 *generation*) domain))))
    (loop repeat count collect (+ (* domain 500000000) (random 500000000 rng)))))

(defun rank-midpoints (scores roots)
  (let* ((valid (make-hash-table :test #'eq))
         (ranks (make-hash-table :test #'eq)))
    (dolist (r roots) (setf (gethash r valid) t))
    (let* ((ranked (stable-sort
                    (loop for entry in scores when (gethash (car entry) valid) collect entry)
                    #'> :key #'cdr))
           (denom (* 2d0 (max 1 (1- (length ranked))))))
      (loop with i = 0 while ranked do
        (let* ((score (cdar ranked))
               (end (+ i (loop for entry in ranked while (= score (cdr entry)) count t)))
               (r (/ (+ i end -1) denom)))
          (loop repeat (- end i) do (setf (gethash (car (pop ranked)) ranks) r))
          (setf i end))))
    ranks))

(defun rank-ess (probabilities)
  (/ 1d0 (loop for p in probabilities sum (* p p))))

(defun rank-top-share (eligible ranks probabilities fraction)
  ;; Allocate a tie crossing the decile boundary proportionally.
  (if (null eligible) 0d0
      (let* ((n (length eligible))
             (k (ceiling n 10))
             (cut (nth (1- k) (sort (mapcar (lambda (r) (gethash r ranks)) eligible) #'<)))
             (better (count-if (lambda (r) (< (gethash r ranks) cut)) eligible))
             (tied (count-if (lambda (r) (= (gethash r ranks) cut)) eligible)))
        (* fraction (loop for r in eligible for a in probabilities
                          for rank = (gethash r ranks)
                          sum (* a (cond ((< rank cut) 1d0)
                                         ((= rank cut) (/ (- k better) tied))
                                         (t 0d0))))))))

(defun rank-distribution (roots parents ranks temperature)
  "Return probabilities in ROOTS order. PARENTS is the actual legacy pool."
  (let ((weights (make-hash-table :test #'eq)) (total (length parents)))
    (unless (and roots (plusp total)) (error "Empty live root pool"))
    (dolist (p parents) (incf (gethash p weights 0)))
    (let* ((eligible (loop for r in roots when (gethash r ranks) collect r))
           (n (length eligible))
           (mass (loop for r in eligible sum (gethash r weights)))
           (fraction (/ mass (float total 1d0)))
           (q (loop for r in eligible collect (/ (gethash r weights) (float mass 1d0))))
           (min-r (when eligible (loop for r in eligible minimize (gethash r ranks))))
           (w (when (and temperature (> n 1))
                (loop for r in eligible for a in q
                      collect (* a (exp (/ (- min-r (gethash r ranks)) temperature))))))
           (scale (reduce #'+ w :initial-value 0d0))
           (soft (loop for x in w collect (/ x scale)))
           (floor (if q (min (* 0.30d0 n) (rank-ess q)) 0d0))
           (mix (if (and w (some (lambda (r) (> (gethash r ranks) min-r)) eligible))
                    0.9d0 0d0)))
      (flet ((blend (k)
               (if (zerop k) q
                   (loop for a in q for b in soft collect (+ (* (- 1d0 k) a) (* k b))))))
        (when (and q (< (rank-ess (blend mix)) floor))
          (let ((lo 0d0) (hi mix))
            (loop repeat 24 for mid = (* 0.5d0 (+ lo hi))
                  do (if (>= (rank-ess (blend mid)) floor) (setf lo mid) (setf hi mid)))
            (setf mix lo)))
        (let* ((p (blend mix)) (rest p)
               (prob (loop for r in roots
                           collect (if (gethash r ranks)
                                       (* fraction (pop rest))
                                       (/ (gethash r weights) (float total 1d0))))))
          (values prob mix (if p (rank-ess p) 0d0) (- 1d0 fraction)
                  (rank-top-share eligible ranks p fraction)))))))

(defun rank-draw (roots probabilities)
  (loop with x = (random 1d0) for r in roots for p in probabilities
        do (decf x p) when (minusp x) return r finally (return (car (last roots)))))

(defun rank-observe (step observation controller)
  (let ((s *rank-state*))
    (when (and (< (length (rank-state-bank s)) 64)
               (not *recurrent-policy-enabled*)
               (or controller (not (cl-gym:cage2-environment-p *current-gym-environment-name*)))
               (member step (if controller '(3 6 12 20) '(0 3 6 9))))
      (let ((copy (when controller (copy-cage2-controller controller))))
        (when copy
          (setf (cage2-controller-scan-state copy)
                (copy-seq (cage2-controller-scan-state controller))))
        (push (cons (copy-seq observation) copy) (rank-state-bank s))))))

(defun rank-signature (root bank)
  ;; Resolution is pure. No commit, register sharing or simulator steps.
  (call-with-fresh-policy-episode
   (lambda ()
     (loop for (obs . controller) in bank
           collect
           (if controller
               (let ((ranking (execute-team-semantic-ranked root obs)))
                 (cons (semantic-action-category-pair (car ranking))
                       (cage2-controller-decision-concrete-action
                        (cage2-controller-resolve-ranking controller ranking))))
               (let ((a (execute-team root obs))) (cons a a)))))))

(defun rank-disagreement (signatures key)
  (let ((m (length signatures)))
    (when (> m 1)
      (let ((rows (apply #'mapcar #'list signatures)))
        (when rows
          (/ (loop for row in rows sum
               (let ((freq (make-hash-table :test #'equalp)))
                 (dolist (a row) (incf (gethash (funcall key a) freq 0)))
                 (- 1d0 (/ (loop for n being the hash-values of freq sum (* n (1- n)))
                           (* 1d0 m (1- m))))))
             (length rows)))))))

(defun rank-probe (s roots)
  (when (and (>= (length roots) 8) (= (length (rank-state-bank s)) 64))
    (let* ((rng (sb-ext:seed-random-state (+ *generation* (rank-state-seed s))))
           (sample (sort (copy-list roots) #'<
                         :key (let ((keys (make-hash-table :test #'eq)))
                                (dolist (r roots) (setf (gethash r keys) (random 100000000 rng)))
                                (lambda (r) (gethash r keys)))))
           (sigs (loop for r in sample repeat 24 collect (rank-signature r (rank-state-bank s)))))
      (push (list (rank-disagreement sigs #'car) (rank-disagreement sigs #'cdr))
            (rank-state-samples s)))))

(defun rank-evidence (s id success)
  (unless (gethash id (rank-state-seen s))
    (setf (gethash id (rank-state-seen s)) t)
    (push id (rank-state-events s))
    (if success
        (setf (rank-state-improved s) t (rank-state-failures s) 0)
        (incf (rank-state-failures s)))))

(defun rank-gym-monitor (s champion)
  (let* ((cl-gym::*selection-observer* nil)
         (cl-gym::*selection-step-counter* (rank-state-monitoring s))
         (*random-state* (make-random-state *random-state*))
         (env *current-gym-environment-name*)
         (seeds (rank-seeds s 1 (rank-state-monitor s)))
         (old (rank-state-reference s))
         (a (loop for seed in seeds collect (cl-gym:rollout champion env seed)))
         (b (loop for seed in seeds collect (cl-gym:rollout old env seed)))
         (diff (mapcar #'- a b)) (n (length diff))
         (delta (/ (reduce #'+ diff) (float n 1d0)))
         (se (sqrt (/ (loop for d in diff sum (expt (- d delta) 2))
                      (* n (1- n))))))
    (setf (rank-state-delta s) delta
          (rank-state-ceiling s)
          (and (equal env "CartPole-v1") (every (lambda (x) (= x 500)) (append a b))))
    (unless (rank-state-ceiling s)
      (rank-evidence s *generation* (> delta se))
      (when (> delta se)
        (setf (rank-state-reference s) (deep-copy-team-via-serialization champion))))))

(defun rank-feedback (s)
  (let* ((samples (rank-state-samples s))
         (d (and (= (length samples) 2) (* 0.5d0 (loop for x in samples sum (second x)))))
         (base (rank-state-baseline s)))
    (setf (rank-state-diversity s) d
          (rank-state-proposal-distance s)
          (and d (* 0.5d0 (loop for x in samples sum (first x))))
          (rank-state-samples s) nil)
    (cond ((null d) (setf (rank-state-low-count s) 0))
          ((null base)
           (push d (rank-state-calibration s))
           (when (= (length (rank-state-calibration s)) 3)
             (setf (rank-state-baseline s)
                   (second (sort (copy-list (rank-state-calibration s)) #'<)))))
          ((<= d (max 0.01d0 (* 0.4d0 base)))
           (when (>= (incf (rank-state-low-count s)) 2) (setf (rank-state-low s) t)))
          (t (setf (rank-state-low-count s) 0)
             (when (>= d (max 0.02d0 (* 0.65d0 base)))
               (setf (rank-state-low s) nil (rank-state-warned s) nil))))
    (let* ((low (and d (rank-state-low s))) (gain (rank-state-improved s))
           (stall (>= (rank-state-failures s) 3))
           (decision (cond ((rank-state-ceiling s) '("ceiling" 1d0))
                           ((and gain low) '("gain-low" 1d0))
                           (gain (list "gain" (/ 1d0 1.2d0)))
                           ((and stall low) '("stall-low" 1.5d0))
                           (stall '("stall" 1.2d0))
                           ((and low (not (rank-state-warned s))) '("low" 1.15d0))
                           (t '("hold" 1d0)))))
      (setf (rank-state-reason s) (first decision))
      (when (string= (first decision) "low") (setf (rank-state-warned s) t))
      (when (or gain stall (rank-state-ceiling s)) (setf (rank-state-failures s) 0))
      (when (member (rank-state-mode s) '(:adaptive :adaptive-islands))
        (setf (rank-state-temperature s)
              (min (rank-state-upper s)
                   (max (rank-state-lower s)
                        (* (rank-state-temperature s) (second decision))))))
      (setf (rank-state-improved s) nil))))

(defun rank-can-start-p ()
  ;; The optional hard cap is for CartPole-v1 only. Reserve one complete
  ;; generation (including its monitor) before touching a new population.
  (let ((s *rank-state*))
    (or (null s) (not (rank-state-budget s))
        (<= (+ (car (rank-state-training s)) (car (rank-state-monitoring s))
               (* 500 (+ (* (length (root-teams)) *online-fitness-episodes*)
                         (if (= (1+ (rank-state-ticks s)) (rank-state-window s))
                             (* 2 (rank-state-monitor s)) 0))))
            (rank-state-budget s)))))

(defun rank-number (x)
  (cond ((null x) "null") ((integerp x) (princ-to-string x))
        (t (format nil "~,9F" (float x 1d0)))))

(defun rank-window (s roots scores)
  (let* ((champion (car (reduce (lambda (a b) (if (> (cdr b) (cdr a)) b a)) scores)))
         (gym-p (and (eq *current-search-mode* :online) (plusp (rank-state-monitor s))))
         (size (rank-state-window s)))
    (unless (equal (rank-state-protocol s) *online-fitness-episodes*)
      (setf (rank-state-protocol s) *online-fitness-episodes*
            (rank-state-first-temp s) (or (rank-state-first-temp s) (rank-state-temperature s))
            (rank-state-temperature s) (rank-state-first-temp s)
            (rank-state-ticks s) 0 (rank-state-low-count s) 0
            (rank-state-failures s) 0 (rank-state-improved s) nil
            (rank-state-samples s) nil (rank-state-calibration s) nil
            (rank-state-baseline s) nil (rank-state-warned s) nil (rank-state-low s) nil
            (rank-state-reference s) nil (rank-state-diversity s) nil
            (rank-state-proposal-distance s) nil))
    (when (and gym-p (not (rank-state-reference s)))
      (setf (rank-state-reference s) (deep-copy-team-via-serialization champion)))
    (incf (rank-state-ticks s))
    (when (member (rank-state-ticks s) (list (floor size 2) size))
      (let ((start (get-internal-real-time)))
        (rank-probe s roots)
        (incf (rank-state-probe-cost s) (- (get-internal-real-time) start))))
    (when (= size (rank-state-ticks s))
      (when gym-p (rank-gym-monitor s champion))
      (let ((old (rank-state-temperature s))
            (path (merge-pathnames "temperature-events.jsonl" (rank-state-directory s))))
        (rank-feedback s)
        (with-open-file (out path :direction :output :if-exists :append :if-does-not-exist :create)
          (format out "{\"generation\":~D,\"role\":\"~(~A~)\",\"mode\":\"~(~A~)\",\"before\":~A,\"after\":~A,\"reason\":\"~A\",\"diversity\":~A,\"baseline\":~A,\"delta\":~A,\"events\":[~{~D~^,~}]}~%"
                  *generation* (rank-state-role s) (rank-state-mode s) (rank-number old)
                  (rank-number (rank-state-temperature s)) (rank-state-reason s)
                  (rank-number (rank-state-diversity s)) (rank-number (rank-state-baseline s))
                  (rank-number (rank-state-delta s)) (rank-state-events s)))
        (setf (rank-state-events s) nil (rank-state-ticks s) 0)))))

(defstruct rank-draws ranks (changes nil) (parents (make-hash-table :test #'eq))
  (ancestors (make-hash-table :test #'eq)) (families (make-hash-table :test #'eq))
  (n 0) (mix 0d0) (ess 0d0) (unknown 0d0) (top 0d0) (limited 0) (unscored 0))

(defun rank-choose (s draws roots parents)
  (let* ((start (get-internal-real-time)) (control (eq (rank-state-mode s) :control))
         (ranks (rank-draws-ranks draws)))
    (multiple-value-bind (prob mix ess u top)
        (rank-distribution roots parents ranks (unless control (rank-state-temperature s)))
      (let ((choice (if control (random-choice parents) (rank-draw roots prob))))
        (incf (rank-draws-n draws))
        (incf (rank-draws-mix draws) mix)
        (incf (rank-draws-ess draws) ess)
        (incf (rank-draws-unknown draws) u)
        (incf (rank-draws-top draws) top)
        (when (< 0 mix 0.9d0) (incf (rank-draws-limited draws)))
        (unless (gethash choice ranks) (incf (rank-draws-unscored draws)))
        (incf (gethash choice (rank-draws-parents draws) 0))
        (incf (rank-state-sample-cost s) (- (get-internal-real-time) start))
        choice))))

(defun rank-child (draws parent child)
  ;; Optional measurement, no simulator calls. Include inactive offspring.
  (let ((s *rank-state*))
    (when (and (rank-state-audit s) (zerop (rank-state-ticks s))
               (<= (rank-draws-n draws) 4) (= (length (rank-state-bank s)) 64))
      (let* ((start (get-internal-real-time))
             (bank (rank-state-bank s))
             (sigs (list (rank-signature parent bank) (rank-signature child bank))))
        (push (rank-disagreement sigs #'cdr) (rank-draws-changes draws))
        (incf (rank-state-probe-cost s) (- (get-internal-real-time) start)))))
  (let ((ancestor (gethash parent (rank-draws-ancestors draws) parent)))
    (setf (gethash child (rank-draws-ancestors draws)) ancestor)
    (incf (gethash ancestor (rank-draws-families draws) 0))))

(defun rank-publish (s d)
  (let* ((n (rank-draws-n d))
         (directory (rank-state-directory s))
         (path (merge-pathnames "selection.csv" directory))
         (temp (merge-pathnames "selection-state.part" directory))
         (state (merge-pathnames "selection-state.json" directory))
         (header (not (probe-file path)))
         (temperature (unless (eq (rank-state-mode s) :control) (rank-state-temperature s))))
    (flet ((avg (v) (and (plusp n) (rank-number (/ v n)))))
      (with-open-file (o path :direction :output :if-exists :append :if-does-not-exist :create)
        (when header
          (write-line "generation,selection,role,temperature,reason,draws,unique_parents,effective_parents,top_share,unscored_mass,unscored_share,rank_mix,limited_share,family_share,action_distance,proposal_distance,probe_count,training_steps,monitor_steps,monitor_delta,sampling_ms,probe_ms,migrants_arrived,migrants_survived,migrants_bred,offspring_change" o))
        (format o "~{~A~^,~}~%"
                (list *generation* (string-downcase (rank-state-mode s))
                      (string-downcase (rank-state-role s)) (if temperature (rank-number temperature) "")
                      (rank-state-reason s) n (hash-table-count (rank-draws-parents d))
                      (or (avg (rank-draws-ess d)) "") (or (avg (rank-draws-top d)) "")
                      (or (avg (rank-draws-unknown d)) "") (or (avg (rank-draws-unscored d)) "")
                      (or (avg (rank-draws-mix d)) "") (or (avg (rank-draws-limited d)) "")
                      (or (avg (loop for v being the hash-values of (rank-draws-families d) maximize v)) "")
                      (if (rank-state-diversity s) (rank-number (rank-state-diversity s)) "")
                      (if (rank-state-proposal-distance s) (rank-number (rank-state-proposal-distance s)) "")
                      (length (rank-state-bank s)) (car (rank-state-training s)) (car (rank-state-monitoring s))
                      (if (rank-state-delta s) (rank-number (rank-state-delta s)) "")
                      (rank-number (/ (* 1000 (rank-state-sample-cost s)) internal-time-units-per-second))
                      (rank-number (/ (* 1000 (rank-state-probe-cost s)) internal-time-units-per-second))
                      (length (rank-state-arrivals s))
                      (count-if (lambda (r) (gethash r (rank-draws-ranks d))) (rank-state-arrivals s))
                      (count-if (lambda (r) (gethash r (rank-draws-parents d))) (rank-state-arrivals s))
                      (if (rank-draws-changes d)
                          (rank-number (/ (reduce #'+ (rank-draws-changes d))
                                          (length (rank-draws-changes d)))) ""))))
      (with-open-file (o temp :direction :output :if-exists :supersede :if-does-not-exist :create)
        (format o "{\"generation\":~D,\"role\":\"~(~A~)\",\"temperature\":~A,\"reason\":\"~A\",\"failures\":~D,\"training_steps\":~D,\"monitor_steps\":~D}~%"
                *generation* (rank-state-role s) (rank-number temperature) (rank-state-reason s)
                (rank-state-failures s) (car (rank-state-training s)) (car (rank-state-monitoring s))))
      (uiop:rename-file-overwriting-target temp state))))
