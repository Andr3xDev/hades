// Creates and updates the users of mongod, and prints one line per change. It never removes any.
// The passwords come on stdin, so that they reach neither argv nor a file.
(() => {
  const AUTHENTICATION_FAILED = 18;
  const UNAUTHORIZED = 13;
  const { databases, passwords } = JSON.parse(require('fs').readFileSync(0, 'utf8'));
  const connect = () => new Mongo('mongodb://127.0.0.1:27017').getDB('admin');

  const logsIn = (db, user, password) => {
    try {
      db.auth(user, password);
      return true;
    } catch (error) {
      if (error.code !== AUTHENTICATION_FAILED) throw error;
      return false;
    }
  };

  const logInAsAdmin = (admin) => {
    const password = passwords.mongodb_admin_password;
    if (logsIn(admin, 'admin', password)) return;
    try {
      // Without any user yet, the localhost exception allows creating the first one.
      admin.createUser({ user: 'admin', pwd: password, roles: ['root'] });
    } catch (error) {
      if (error.code !== UNAUTHORIZED) throw error;
      throw new Error(
        'mongod rejects mongodb_admin_password. To change it, restore the previous value in ' +
          'Infisical, or log in on clio with the previous one (mongosh -u admin -p) and run ' +
          "db.getSiblingDB('admin').changeUserPassword('admin', passwordPrompt()) with the new one."
      );
    }
    print('created user admin');
    admin.auth('admin', password);
  };

  const reconcile = (admin, name) => {
    const db = admin.getSiblingDB(name);
    const password = passwords[`mongodb_${name}_password`];
    const roles = [{ role: 'readWrite', db: name }];
    const user = db.getUser(name);
    if (!user) {
      db.createUser({ user: name, pwd: password, roles });
      print(`created user ${name}`);
      return;
    }
    if (user.roles.length !== 1 || user.roles[0].role !== 'readWrite' || user.roles[0].db !== name) {
      db.updateUser(name, { roles });
      print(`restored the role of user ${name}`);
    }
    // The server never returns a password: logging in is the only way to compare.
    if (!logsIn(connect().getSiblingDB(name), name, password)) {
      db.updateUser(name, { pwd: password });
      print(`changed the password of user ${name}`);
    }
  };

  try {
    const admin = connect();
    logInAsAdmin(admin);
    databases.forEach((name) => reconcile(admin, name));
  } catch (error) {
    print(`error: ${error.message}`);
    quit(1);
  }
})();
