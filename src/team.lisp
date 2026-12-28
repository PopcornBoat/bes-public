;; Adapted from cl-tpg for BES Showcase, 2026-12-27. See NOTICE.md.
(in-package :cl-tpg)

(defparameter *team-id-generator* (make-counter))

(defstruct team
  (id (funcall *team-id-generator*))
  (learners (loop repeat *init-num-learners* collect (make-learner))))

(defvar *on-visit* nil
  "Optional observer receiving a team, ordered bids and the selected learner.")

(defun execute-team-to-terminal (team observation)
  "Traverse TEAM and return the terminal winner and its registers.

Every learner in the visited team bids through register zero.
A winning reference continues traversal with the same observation."
  (labels ((traverse (current visited depth)
             (when (>= depth +max-team-traversal-depth+)
               (error "TPG traversal exceeded the ~D-team safety limit."
                      +max-team-traversal-depth+))
             (when (member current visited :test #'eq)
               (error "Cycle encountered while executing TPG at team ~A."
                      (team-id current)))
             (let ((bids nil)
                   (winner nil)
                   (winning-bid nil)
                   (winning-registers
                     (make-array +num-registers+
                                 :element-type 'double-float))
                   (register-buffer
                     (make-array +num-registers+
                                 :element-type 'double-float)))
               ;; Retain only the current winner instead of allocating an
               ;; evaluation triple and list for every learner on every row.
               (dolist (learner (team-learners current))
                 (multiple-value-bind (learner-bid registers)
                     (bid learner observation register-buffer)
                   (when *on-visit* (push learner-bid bids))
                   (when (or (null winner)
                             (> learner-bid winning-bid))
                     (setf winner learner
                           winning-bid learner-bid)
                     (replace winning-registers registers))))
               (unless winner
                 (error "Cannot execute empty team ~A." (team-id current)))
               (when *on-visit* (funcall *on-visit* current (nreverse bids) winner))
               (let ((act (learner-action winner)))
                 (if (eq (action-type act) :atomic)
                     (values winner winning-registers)
                     (traverse (action-action act)
                               (cons current visited)
                               (1+ depth)))))))
    (traverse team nil 0)))

(defun execute-team (team observation)
  "Return the atomic action at the end of the winning path."
  (action-action (learner-action (execute-team-to-terminal team observation))))

(defun closure (team)
  "Returns a list of all teams reachable from TEAM (including itself)."
  (let ((visited (make-hash-table :test 'eq)))
    (labels ((traverse (current)
	       (unless (gethash current visited)
		 (setf (gethash current visited) t)
		 (dolist (learner (team-learners current))
		   (let ((act (learner-action learner)))
		     (when (eq (action-type act) :reference)
		       (traverse (action-action act))))))))
      (traverse team))
    (loop for key being the hash-keys of visited collect key)))

(defun teams-complexity (teams)
  "Return team, learner, instruction, max-team, and max-program counts."
  (let ((team-count 0)
        (learner-count 0)
        (instruction-count 0)
        (max-team-size 0)
        (max-program-size 0))
    (dolist (team teams)
      (let ((team-size (length (team-learners team))))
        (incf team-count)
        (incf learner-count team-size)
        (setf max-team-size (max max-team-size team-size))
        (dolist (learner (team-learners team))
          (let ((program-size
                  (length
                   (program-instructions (learner-program learner)))))
            (incf instruction-count program-size)
            (setf max-program-size
                  (max max-program-size program-size))))))
    (values team-count learner-count instruction-count
            max-team-size max-program-size)))

(defun team-complexity (team)
  "Return complexity counts for the graph reachable from TEAM."
  (teams-complexity (closure team)))

(defun creates-cycle-p (current-team target-team)
  "Returns T if the target-team has a path back to current-team."
  (member current-team (closure target-team) :test #'eq))

(defun clone-team (team)
  "Make a new root. Only its learners can be mutated."
  (make-team :learners (mapcar #'clone-learner (team-learners team))))
