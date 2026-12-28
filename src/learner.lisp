;; Adapted from cl-tpg for BES Showcase, 2026-12-27. See NOTICE.md.
(in-package :cl-tpg)

(defparameter *learner-id-generator* (make-counter))

(defstruct action
  (type :atomic)
  (action (random *num-actions*)))

(defstruct learner
  (id (funcall *learner-id-generator*))
  (program (make-program))
  (action (make-action)))

(defun bid (learner observations &optional register-buffer)
  "Return the bid and registers from a single execution."
  (let ((registers (execute-program (learner-program learner) observations register-buffer)))
    (values (aref registers +bid-register+) registers)))

(defun clone-learner (learner)
  "Copy instructions and the action wrapper. Referenced teams stay immutable."
  (make-learner
   :program (clone-program (learner-program learner))
   :action (copy-action (learner-action learner))))
