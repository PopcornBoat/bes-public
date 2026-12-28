(load (merge-pathnames "../load.lisp" *load-truename*))
(in-package :cl-tpg)

;; The adapter sends either a flat observation or END followed by fitness.
(defun evaluate (root generation)
  (format t "BEGIN ~D~%" generation)
  (finish-output)
  (let ((*read-eval* nil) (*read-default-float-format* 'double-float))
    (loop for line = (read-line) do
      (with-input-from-string (stream line)
        (let ((first (read stream)))
          (when (eq first 'end) (return (read stream)))
          (let ((x (make-array *num-observations* :element-type 'double-float)))
            (setf (aref x 0) (coerce first 'double-float))
            (loop for i from 1 below *num-observations*
                  do (setf (aref x i) (coerce (read stream) 'double-float)))
            (format t "ACT ~D~%" (execute-team root x))
            (finish-output)))))))

(destructuring-bind (seed generations population observations actions)
    (mapcar #'parse-integer (cdr sb-ext:*posix-argv*))
  (evolve #'evaluate :seed seed :generations generations :population population
          :observations observations :actions actions
          :on-generation
          (lambda (gen root best mean)
            (format t "GEN ~D ~,2F ~,2F ~D~%" gen best mean (team-complexity root))
            (finish-output))))
