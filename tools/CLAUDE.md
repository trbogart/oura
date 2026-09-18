Script to copy data files from SOURCE_DIR to TARGET_DIR/<date>,
where <date> is in first 8 characters in file name.

For example, "C:\Users\trbog\Dropbox\Documents\OSCAR_Data\Profiles\trbogart\ResMed_23183037046\Backup\DATALOG\2019\20190403*" 
  to "C:\Users\trbog\Dropbox\Documents\Health &Fitness\Sleep\DATALOG\20190403."

Support Ant-style wildcards in source directory.

Do not override existing files.

Add arguments to override default source and destination.

Use modern path handling.