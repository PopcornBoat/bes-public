;; Adapted from cl-tpg for BES Showcase, 2026-12-27. See NOTICE.md.
(in-package :cl-tpg)

(defun soft-growth-probability (base-probability current-size soft-size)
  "Reduce growth pressure smoothly above SOFT-SIZE without forbidding growth.

The inverse-square taper keeps every size below the hard limit reachable, but
causes additions and deletions to approach neutral expected drift rather than
allowing permanent positive bloat pressure."
  (if (<= current-size soft-size)
      base-probability
      (* base-probability
         (expt (/ (coerce soft-size 'double-float)
                  (coerce current-size 'double-float))
               2))))

(defun add-instruction-p (current-size)
  "Return true using soft-limited instruction-addition pressure."
  (coin-flip
   (soft-growth-probability
    *p-add-instr* current-size *soft-program-size*)))

(defun delete-instruction-p ()
  "Returns T with *p-del* likelihood."
  (coin-flip *p-del-instr*))

(defun swap-instructions-p ()
  "Returns T with *p-swap* likelihood."
  (coin-flip *p-swap-instrs*))

(defun mutate-constant-p ()
  "Returns T with *p-mut-constant* likelihood."
  (coin-flip *p-mut-constant*))

(defun mutate-constant-sign-p ()
  "Returns T with *p-mut-constant-sign* likelihood."
  (coin-flip *p-mut-constant-sign*))

(defun perturbed-constant-value (value)
  "Return VALUE plus bounded Gaussian mutation noise and optional sign flip."
  (let* ((u1 (max 1.0d-12 (random 1.0d0)))
         (u2 (random 1.0d0))
         (z (* (sqrt (* -2.0d0 (log u1)))
               (cos (* 2.0d0 pi u2))))
         (result (+ (coerce value 'double-float) (* 0.1d0 z))))
    (if (mutate-constant-sign-p) (- result) result)))

(defun mutate-program-p ()
  "Returns T with *p-mut* likelihood."
  (coin-flip *p-mut*))

(defun add-instruction (program)
  "Adds a new instruction to a program at a random position."
  (let* ((instructions (program-instructions program))
	 (num-instructions (length instructions))
	 (i (random (1+ num-instructions))))
    (when (< num-instructions *max-program-size*)
      (vector-push-extend nil instructions)
      (loop for j downfrom num-instructions above i
	    do (setf (aref instructions j) (aref instructions (1- j))))
      (setf (aref instructions i) (make-instruction)))
    program))

(defun delete-instruction (program)
  "Remove a random instruction from a program."
  (let* ((instructions (program-instructions program))
	 (num-instructions (length instructions)))
    (when (> num-instructions 1)
      (let ((i (random num-instructions)))
	(loop for j from i below (1- num-instructions)
	      do (setf (aref instructions j) (aref instructions (1+ j))))
	(vector-pop instructions)))
    program))

(defun swap-instructions (program)
  "Swap two random instructions in a program."
  (let* ((instructions (program-instructions program))
	 (num-instructions (length instructions)))
    (when (> num-instructions 1)
      (let ((i (random num-instructions))
	    (j (random num-instructions)))
	(rotatef (aref instructions i)
		 (aref instructions j))))
    program))

(defun mutate-constant (program)
  "Mutate a random constant in a program."
  (let* ((instructions (program-instructions program))
	   (instructions-with-constants
	     (remove-if-not #'instruction-has-constant-p instructions)))
	;; REMOVE-IF-NOT preserves the vector type.  An empty result is therefore
	;; #(), which is true in Common Lisp, rather than NIL.  Test its length so
	;; unary/observation-only programs do not call RANDOM-CHOICE on #().
      (when (plusp (length instructions-with-constants))
	(let* ((instr (random-choice instructions-with-constants))
	       (slots (remove nil
			      (list (when (eq (instruction-src1-type instr) :const)
				      :src1)
				    (when (eq (instruction-src2-type instr) :const)
				      :src2)))))
	  (case (random-choice slots)
	    (:src1
	     (setf (instruction-src1-val instr)
		   (perturbed-constant-value
                    (instruction-src1-val instr))))

	    (:src2
	     (setf (instruction-src2-val instr)
		   (perturbed-constant-value
                    (instruction-src2-val instr)))))))

      program))

(defun mutate-program (program)
  "Apply independent edits to an owned instruction vector."
  (when (mutate-program-p)
    (when (add-instruction-p (length (program-instructions program)))
      (add-instruction program))
    (when (delete-instruction-p) (delete-instruction program))
    (when (swap-instructions-p) (swap-instructions program))
    (when (mutate-constant-p) (mutate-constant program)))
  program)

(defun add-learner-p (current-size)
  "Return true using soft-limited learner-addition pressure."
  (coin-flip
   (soft-growth-probability
    *p-add* current-size *soft-num-learners*)))

(defun delete-learner-p ()
  "Returns T with likelihood *p-del*."
  (coin-flip *p-del*))

(defun mutate-action-p ()
  "Returns T with likelihood *p-act*."
  (coin-flip *p-act*))

(defun mutate-learner-p ()
  "Returns T with likelihood *p-mut*."
  (coin-flip *p-mut*))

(defun swap-learners-p ()
  "Returns T with likelihood *p-swap*."
  (coin-flip *p-swap*))

(defun add-learner (team)
  "Add a new learner to a team."
  (when (< (length (team-learners team)) *max-num-learners*)
    (push (make-learner) (team-learners team)))
  team)

(defun delete-learner (team)
  "Delete a random learner from a team."
  (let* ((learners (team-learners team))
	 (num-learners (length learners))
	 (idx (random num-learners))
	 (learner (nth idx learners)))
    (when (> num-learners 1)
      (setf (team-learners team) (delete learner learners :count 1 :test #'eq))))
  team)

(defun swap-learners (team)
  "Swap the actions of two random learners on a team."
  (let* ((learners (team-learners team))
	 (num-learners (length learners)))
    (when (> num-learners 1)
      (let* ((learner-1 (random-choice learners))
	     (learner-1-action (learner-action learner-1))
	     (learner-2 (random-choice (remove learner-1 learners :test #'eq)))
	     (learner-2-action (learner-action learner-2)))
	(setf (learner-action learner-1) learner-2-action)
	(setf (learner-action learner-2) learner-1-action))))
  team)

(defvar *targets* nil "Immutable parent teams eligible for new references.")

(defun mutate-action (team)
  (let* ((learner (random-choice (team-learners team)))
         (target (and *targets* (coin-flip 0.35) (random-choice *targets*))))
    ;; A bounded closure also bounds traversal depth, even if all edges form a chain.
    (setf (learner-action learner)
          (if (and target (not (creates-cycle-p team target))
                   (< (length (closure target)) +max-team-traversal-depth+))
              (make-action :type :reference :action target)
              (make-action))))
  team)

(defun mutate-learner (team)
  "Mutate the learner by mutating its program."
  (let* ((learners (team-learners team))
	 (learner (random-choice learners)))
    (mutate-program (learner-program learner))))

(defun mutate-team (team)
  "Mutate a team by swapping the actions of two randomly chosen learners,
   or by adding learners, by removing learners, changing learners' actions
   or by mutating the learners' programs."
  (when (add-learner-p (length (team-learners team)))
    (add-learner team))
  (when (delete-learner-p)
    (delete-learner team))
  (when (mutate-learner-p)
    (mutate-learner team))
  (when (mutate-action-p)
    (mutate-action team))
  (when (swap-learners-p)
    (swap-learners team))
  team)
