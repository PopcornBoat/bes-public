(require :asdf)
(require :sb-posix)
(asdf:load-system :cl-tpg)
(in-package :cl-tpg)

(defun project-read-form (path)
  (with-open-file (stream path)
    (let ((*read-eval* nil))
      (read stream))))

(defun project-write-text (path text)
  (with-open-file (stream path :direction :output :if-exists :supersede
                              :if-does-not-exist :create)
    (write-line text stream)))

(defun project-best-observer (directory)
  "Publish the initial best and subsequent changed incumbents."
  (let* ((directory (uiop:ensure-directory-pathname directory))
         (marker (merge-pathnames "best-structure.tsv" directory))
         (temporary (merge-pathnames "best-structure.part" directory))
         (previous nil)
         (last-snapshot nil)
         (revision 0))
    (lambda (checkpoint)
      (unless (and previous (eq *best-team* (sb-ext:weak-pointer-value previous)))
        (let* ((next (1+ revision))
               (snapshot (merge-pathnames (format nil ".bes-view-~D.checkpoint" next) checkpoint)))
          (sb-posix:link (namestring checkpoint) (namestring snapshot))
          (unwind-protect
               (progn
                 (project-write-text
                  temporary
                  (format nil "~D~C~D~C~,8F~C~A"
                          next #\Tab *generation* #\Tab *best-fitness* #\Tab
                          (or (getf *official-guided-best-evaluation* :stage) "best")))
                 (uiop:rename-file-overwriting-target temporary marker)
                 (let ((obsolete last-snapshot))
                   (setf revision next
                         last-snapshot snapshot
                         previous (sb-ext:make-weak-pointer *best-team*))
                   (when obsolete (ignore-errors (delete-file obsolete)))))
            (unless (= next revision) (ignore-errors (delete-file snapshot)))))))))

(defun project-check-start (mode environment root)
  (let ((score (if (eq mode :offline)
                   (if *offline-training-dataset*
                       (semantic-offline-reference-fitness root)
                       (funcall *fitness-fn* root))
                   (progn
                     (when (and (eq mode :official-guided)
                                (zerop (dataset-size *teacher-reference-dataset*)))
                       (error "DAgger startup probe generated no teacher rows."))
                     (cl-gym:rollout root environment *current-search-seed*)))))
    (unless (realp score)
      (error "Startup probe produced invalid fitness ~S." score))
    (format t "~&Startup probe passed, sample score ~A.~%" score)))

(defun project-listen-for-migrants (listener)
  (loop
    (usocket:with-connected-socket (client (usocket:socket-accept listener))
      (handler-case
          (let* ((*read-eval* nil)
                 (message (read (usocket:socket-stream client) nil nil)))
            (when (and (eq (getf message :type) :migrant)
                       (member (who-am-i) (get-neighbour-ids (getf message :from))))
              (receive-migrant-over-socket message)))
        (error (condition)
          (format *error-output* "~&Migration error: ~A~%" condition))))))

(defun project-run-worker (request settings)
  (destructuring-bind (&key directory group island threads module prefix
                         generation-limit smoke migration selection exploration) settings
    (flet ((local (name) (merge-pathnames name (uiop:ensure-directory-pathname directory)))
           (common (name) (merge-pathnames name (uiop:ensure-directory-pathname group))))
      (setf *cached-island-id* island
            *num-threads* threads
            *topology* nil
            *search-checkpoint-prefix* prefix
            *search-generation-limit* generation-limit
            *generation-metrics-file* (local "fitness.csv")
            cl-gym::*environment-registration-module* module)
      ;; Standalone specialist and racing subprocesses inherit this identity.
      ;; In a network-isolated container they cannot infer it from a UDP route.
      (sb-posix:setenv "BES_PROJECT_ISLAND_ID" (princ-to-string island) 1)
      (configure-rank selection directory)
      (configure-action-search exploration directory)
      (when smoke
        (setf cl-gym::*rollout-step-limit* 4
              *search-preflight*
              (lambda (mode environment root)
                (project-check-start mode environment root)
                (project-write-text (local "smoke.ok") "passed")
                (throw 'search-stop-requested nil))))
      (unless smoke
        (setf *best-checkpoint-observer* (project-best-observer directory)))
      (setf *search-generation-hook*
            (lambda ()
              (when (probe-file (local "save.request"))
                (when *best-team* (save-best-team))
                (delete-file (local "save.request")))))
      (let ((listener nil)
            (migration-thread nil))
        (unwind-protect
             (progn
               (when (and migration (not smoke))
                 (setf listener (usocket:socket-listen "127.0.0.1" 0))
                 (project-write-text (local "migration.port")
                                     (princ-to-string (usocket:get-local-port listener)))
                 (loop until (probe-file (common "migration.sexp"))
                       do (when (probe-file (common "stop.request"))
                            (return-from project-run-worker))
                          (sleep 0.1))
                 (let ((configuration (project-read-form (common "migration.sexp"))))
                   (setf *managed-island-endpoints* (getf configuration :endpoints)
                         *topology* (getf configuration :topology)))
                 (setf migration-thread
                       (bt:make-thread (lambda () (project-listen-for-migrants listener))
                                       :name "project migration")))
               (ecase (getf request :type)
                 (:start-search (handle-start-search request))
                 (:resume-search (handle-resume-search request)))
               (let ((worker (first *server-threads*)))
                 (unless worker (error "The search request was rejected."))
                 (loop while (bt:thread-alive-p worker)
                       do (when (probe-file (common "stop.request"))
                            (request-search-stop))
                          (sleep 0.1))
                 (bt:join-thread worker))
               (when *last-search-failure*
                 (error "Search failed: ~A" (getf *last-search-failure* :message)))
               (cond
                 (smoke (unless (probe-file (local "smoke.ok"))
                          (error "Startup probe ended without completing.")))
                 (*best-team* (save-best-team))))
          (when listener (ignore-errors (usocket:socket-close listener)))
          (when (and migration-thread (bt:thread-alive-p migration-thread))
            (bt:destroy-thread migration-thread)))))))

(destructuring-bind (request settings) (uiop:command-line-arguments)
  (unwind-protect
       (project-run-worker (project-read-form request) (project-read-form settings))
    (ignore-errors (py4cl2:pystop))))
