(in-package :cl-tpg)

;; This state belongs to the dedicated BES project worker. Neither the evaluator
;; nor checkpoint serialization depends on it.
(defstruct action-search mode seed window directory (temp 1.5d0) (reason "initial")
  deltas pending version (steps (list 0)) (changed 0) (positive 0)
  (built 0) (replayed 0) (submitted 0) (outside 0) (updates 0))

(defun configure-action-search (opts directory)
  (setf *action-search*
        (when opts
          (destructuring-bind (&key mode window seed) opts
            (assert (and (member mode '(:control :rank :bid :hybrid)) (>= window 2)))
            (make-action-search :mode mode :seed seed :window window
                                :directory (uiop:ensure-directory-pathname directory))))))

(defun action-sample (costs temp)
  "Softmax of negative costs, shifted to avoid underflow of all weights."
  (let* ((minimum (reduce #'min costs))
         (weights (mapcar (lambda (x) (exp (/ (- minimum x) temp))) costs))
         (sum (reduce #'+ weights))
         (draw (random sum)))
    (loop for w in weights for i from 0
          when (minusp (decf draw w)) return (values i (/ w sum))
          finally (return (values (1- (length weights)) (/ (car (last weights)) sum))))))

(defun action-front (xs index)
  (let ((item (nth index xs)))
    (cons item (remove item xs :test #'eq :count 1))))

(defun action-choose (team obs controller ranked mode temp)
  "Perturb only a probe. Bids are normalized within each visited Team.
Return the full order for the unchanged Controller, and the random draw log."
  (let* ((trace nil)
         (pool
           (if (member mode '(:bid :hybrid))
               (let ((*action-local-order*
                       (lambda (node entries)
                         (let* ((hi (second (first entries)))
                                (lo (second (car (last entries))))
                                (span (max 1d-9 (- hi lo)))
                                (costs (loop for e in entries collect
                                         (* 5d0 (/ (- hi (second e)) span)))))
                           (multiple-value-bind (i prob) (action-sample costs temp)
                             (push (list (team-id node) i prob hi (second (nth i entries))) trace)
                             (action-front entries i))))))
                 (execute-team-semantic-ranked team obs))
               ranked))
         ;; Only sample candidates deliverable when moved to the front.
         ;; Retain the complete ordering for Controller fallback and scheduling.
         (indices (loop for a in pool for i from 0
                        for d = (cage2-controller-resolve-ranking controller (action-front pool i))
                        when (eql 0 (cage2-controller-decision-rank d)) collect i)))
    (if (and indices (member mode '(:rank :hybrid)))
        (multiple-value-bind (k prob)
            (action-sample (mapcar (lambda (i) (float i 1d0)) indices) temp)
          (values (action-front pool (nth k indices)) (nreverse trace) prob))
        (values pool (nreverse trace) nil))))

(defun action-temperature-feedback (s delta)
  ;; Count paired opportunities, including unchanged outcomes. No time schedule.
  (unless (eq :control (action-search-mode s))
    (push delta (action-search-deltas s))
    (let* ((ds (action-search-deltas s)) (n (length ds)))
      (when (>= n (action-search-window s))
        (let* ((mean (/ (reduce #'+ ds) n))
               (se (sqrt (/ (loop for x in ds sum (expt (- x mean) 2)) (* n (1- n)))))
               (old (action-search-temp s)))
          (multiple-value-bind (why factor)
              (cond ((> mean se) (values "gain" 0.85d0))
                    ((or (< mean (- se)) (and (minusp mean) (notany #'plusp ds))) (values "harm" 0.75d0))
                    ((every #'zerop ds) (values "stall" 1.25d0))
                    (t (values "uncertain" 1.05d0)))
            (setf (action-search-reason s) why
                  (action-search-temp s) (max 0.35d0 (min 4d0 (* old factor)))
                  (action-search-deltas s) nil)
            (unless (= old (action-search-temp s)) (incf (action-search-updates s)))))))))

(defun action-admit-pending (s nominations)
  "One frozen, greedy-replayed graph per ordinary admission batch at most."
  (let ((entry (action-search-pending s)))
    (setf (action-search-pending s) nil)
    (when (and entry (= (action-search-version s) *official-guided-incumbent-version*))
      (incf (action-search-submitted s))
      (setf nominations
            (official-admission-add-nomination nominations
                (cons (getf entry :graph) (getf entry :score)) :action-temperature)))
    nominations))

(defun action-rollout (s graph seed &optional step forced expected)
  "Capture actual deliveries after bridge verification. Only STEP can be overridden."
  (let* ((records nil) (frames nil)
         (cl-gym::*selection-observer* nil)
         (cl-gym::*selection-step-counter* (action-search-steps s))
         (cl-gym::*action-record*
           (lambda (i decision concrete reward)
             (push (list i concrete (semantic-action-category-pair
                                    (cage2-controller-decision-semantic-action decision))
                         reward (cage2-controller-decision-rank decision)) records)))
         (cl-gym::*action-probe*
           (lambda (i ranked obs controller)
             (cond ((null step)
                    (let ((copy (copy-cage2-controller controller)))
                      (setf (cage2-controller-scan-state copy)
                            (copy-seq (cage2-controller-scan-state controller)))
                      (push (list i ranked (copy-seq obs) copy) frames))
                    ranked)
                   ((and forced (= step i))
                    (unless (and (equalp obs (third expected))
                                 (= (cage2-controller-decoy-mask controller)
                                    (cage2-controller-decoy-mask (fourth expected)))
                                 (equal (mapcar #'semantic-action-category-pair ranked)
                                        (mapcar #'semantic-action-category-pair (second expected))))
                      (error "Paired action prefix mismatch at ~D" i))
                    forced)
                   (t ranked))))
         (score (cl-gym:rollout graph *current-gym-environment-name* seed)))
    (values score (nreverse records) (nreverse frames))))

(defun action-gate (obs frames)
  "Choose the two current categorical inputs that isolate the probe most
from other observed contexts. No host labels, time or history in the graph."
  (let ((rest (mapcar #'third frames)) (used nil))
    (loop repeat 2
          do (let* ((indices (loop for i below (length obs) unless (assoc i used) collect i))
                    (i (first (stable-sort indices #'< :key
                         (lambda (j) (count (aref obs j) rest :key (lambda (x) (aref x j)) :test #'=)))))
                    (v (position (aref obs i) (active-read-only-register-values) :test #'=)))
               (unless v (return-from action-gate nil))
               (push (list i v) used)
               (setf rest (remove-if-not (lambda (x) (= (aref x i) (aref obs i))) rest))))
    (nreverse used)))

(defun action-same-outcomes (a b)
  ;; Moving a candidate may change only its Controller rank. That is a null
  ;; intervention, not a different trajectory. Keep ranks in the trace.
  (and (= (length a) (length b))
       (every (lambda (x y) (equalp (subseq x 0 4) (subseq y 0 4))) a b)))

(defun action-first-change (base actual)
  (loop for a in base for b in actual for i from 0
        unless (= (second a) (second b)) return i))

(defun action-build-child (s graph frame frames pair concrete seed baseline records)
  "Try one ordinary conditional learner. Replay the entire offspring greedily.
The discovery score is never promotion evidence."
  (destructuring-bind (step ranked obs controller) frame
    (declare (ignore ranked))
    (let* ((gate (action-gate obs frames))
           (terminal (nth-value 2 (execute-team-semantic-ranked graph obs)))
           (root-p (>= (length (team-learners terminal)) *max-num-learners*))
           (target (if root-p graph terminal)))
      (when (and gate (< (length (team-learners target)) *max-num-learners*)
                 (find (first pair) *semantic-36-targets*))
        (let* ((spec (list :probe obs :predicates gate :margin 1000d0
                           :target (first pair) :response (second pair)
                           :terminal (team-id terminal) :insertion (if root-p :root :terminal)))
               (child (incubation-child graph spec)))
          (when child
            (incf (action-search-built s))
            (let* ((order (execute-team-semantic-ranked child obs))
                   (decision (cage2-controller-resolve-ranking controller order)))
              (when (and (equal pair (semantic-action-category-pair (first order)))
                         (= concrete (cage2-controller-decision-concrete-action decision)))
                (multiple-value-bind (score replay) (action-rollout s child seed step)
                  (let ((gain (- score baseline)))
                    (when (and (plusp gain) (eql step (action-first-change records replay))
                               (action-same-outcomes (subseq records 0 step) (subseq replay 0 step))
                               (= concrete (second (nth step replay))))
                      (incf (action-search-replayed s))
                      (when (or (null (action-search-pending s))
                                (> gain (getf (action-search-pending s) :gain)))
                        (setf (action-search-pending s)
                              (list :graph child :gain gain :score score))))
                    (return-from action-build-child (list :gate gate :team (team-id target)
                                                          :greedy-delta gain :actual replay)))))))
          (list :gate gate :team (team-id target) :inactive t))))))

(defun action-publish (s before delta event)
  (let ((file (merge-pathnames "actions.csv" (action-search-directory s)))
        (stats (official-admission-lane-statistics :action-temperature)))
    (with-open-file (log (merge-pathnames "action-events.sexp" (action-search-directory s))
                         :direction :output :if-does-not-exist :create :if-exists :append)
      (let ((*print-pretty* nil) (*print-length* nil) (*print-level* nil))
        (write (list :generation *generation* :version (action-search-version s)
                     :mode (action-search-mode s) :temperature before :delta delta
                     :next (action-search-temp s) :feedback (action-search-reason s)
                     :event event) :stream log)
        (terpri log)))
    (with-open-file (out file :direction :output :if-exists :append :if-does-not-exist :create)
      (when (zerop (file-length out))
        (write-line "generation,action_mode,action_reason,action_t,action_next,action_updates,action_delta,action_changed,action_positive,action_outside,action_built,action_replayed,action_submitted,action_admitted,action_promoted,action_steps" out))
      (format out "~{~A~^,~}~%"
              (list *generation* (string-downcase (action-search-mode s))
                    (action-search-reason s) (rank-number before) (rank-number (action-search-temp s))
                    (action-search-updates s) (rank-number delta) (action-search-changed s)
                    (action-search-positive s) (action-search-outside s)
                    (action-search-built s) (action-search-replayed s) (action-search-submitted s)
                    (getf stats :evidence-admitted 0) (getf stats :promoted 0)
                    (car (action-search-steps s)))))))

(defun action-temperature-cycle (s)
  (when (and *best-team* (official-admission-active-p) (eq *current-search-mode* :official-online))
    (unless (eql (action-search-version s) *official-guided-incumbent-version*)
      (setf (action-search-pending s) nil (action-search-deltas s) nil
            (action-search-version s) *official-guided-incumbent-version*))
    (let* ((graph *best-team*) (mode (action-search-mode s))
           (before (if (eq mode :control) 0d0 (action-search-temp s)))
           ;; Namespace 9 is separate from training, promotion and discovery streams 0..8.
           (key (official-guided-derived-root (action-search-seed s) 488909))
           (seed (logior (ash 9 +official-guided-seed-payload-bits+)
                         (1+ (mod (official-guided-mix64 (+ key *generation*))
                                  +official-guided-seed-payload-mask+))))
           (*random-state* (sb-ext:seed-random-state seed)))
      (when (eq mode :control)
        (setf (action-search-temp s) 0d0 (action-search-reason s) "greedy"))
      (multiple-value-bind (baseline records frames) (action-rollout s graph seed)
        (unless frames (error "CAGE2 action probe requires post-opening Controller decisions."))
        (let* ((frame (nth (random (length frames)) frames))
               (step (first frame)) (original (second frame))
               (obs (third frame)) (controller (fourth frame))
               (keys (mapcar #'semantic-action-category-pair original)))
          (multiple-value-bind (ranking local prob)
              (action-choose graph obs controller original mode before)
            (multiple-value-bind (result actual) (action-rollout s graph seed step ranking frame)
              (let* ((diff (action-first-change records actual))
                     (delta (- result baseline))
                     (delivered (nth step actual))
                     (pair (third delivered))
                     (changed (eql step diff))
                     (compiled nil))
                (unless (and (equalp (subseq records 0 step) (subseq actual 0 step))
                             (or changed (action-same-outcomes records actual))
                             (or (not (eq mode :control)) (equalp records actual)))
                  (error "Non-reproducible paired trajectory seed ~D step ~D" seed step))
                (when changed
                  (incf (action-search-changed s))
                  (unless (member pair keys :test #'equal) (incf (action-search-outside s)))
                  (when (plusp delta)
                    (incf (action-search-positive s))
                    (setf compiled (action-build-child s graph frame frames pair (second delivered)
                                                       seed baseline records))))
                (action-temperature-feedback s delta)
                (action-publish s before delta
                  (list :seed seed :step step :obs obs :mask (cage2-controller-decoy-mask controller)
                        :original keys :sampled (mapcar #'semantic-action-category-pair ranking)
                        :local-draws local :rank-probability prob :original-action (nth step records)
                        :delivered delivered :baseline baseline :sample result :child compiled
                        :greedy-trace records :sample-trace actual))))))))))
