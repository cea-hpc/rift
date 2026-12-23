#
# Copyright (C) 2025 CEA
#
# This file is part of Rift project.
#
# This software is governed by the CeCILL license under French law and
# abiding by the rules of distribution of free software.  You can  use,
# modify and/ or redistribute the software under the terms of the CeCILL
# license as circulated by CEA, CNRS and INRIA at the following URL
# "http://www.cecill.info".
#
# As a counterpart to the access to the source code and  rights to copy,
# modify and redistribute granted by the license, users are provided only
# with a limited warranty  and the software's author,  the holder of the
# economic rights,  and the successive licensors  have only  limited
# liability.
#
# In this respect, the user's attention is drawn to the risks associated
# with loading,  using,  modifying and/or developing or reproducing the
# software by the user in light of its specific status of free software,
# that may mean  that it is complicated to manipulate,  and  that  also
# therefore means  that it is reserved for developers  and  experienced
# professionals having in-depth computer knowledge. Users are therefore
# encouraged to load and test the software's suitability as regards their
# requirements in conditions enabling the security of their systems and/or
# data to be ensured and,  more generally, to use and operate it in the
# same conditions as regards security.
#
# The fact that you are presently reading this means that you have had
# knowledge of the CeCILL license and that you accept its terms.
#

# Embedded git-diff fixtures contain long lines that must stay intact.
# ruff: noqa: E501

import os
import textwrap

from rift import RiftError
from rift.patches import get_packages_from_patch

from .test_utils import RiftProjectTestCase, make_temp_file


class PatchTest(RiftProjectTestCase):
    def test_package_rpm_modified(self):
        """Test detect modified RPM package in patch"""
        self.make_pkg("pkg")
        patch = make_temp_file(
            textwrap.dedent("""
                diff --git a/packages/pkg/pkg.spec b/packages/pkg/pkg.spec
                index d1a0d0e7..b3e36379 100644
                --- a/packages/pkg/pkg.spec
                +++ b/packages/pkg/pkg.spec
                @@ -1,6 +1,6 @@
                 Name:    pkg
                 Version:        1.0
                -Release:        1
                +Release:        2
                 Summary:        A package
                 Group:          System Environment/Base
                 License:        GPL
                @@ -14,6 +14,7 @@ Provides:       pkg-provide
                 A package
                 %prep
                 %build
                +echo add build step
                 # Nothing to build
                 %install
                 # Nothing to install
                """)
        )
        with open(patch.name) as p:
            (updated, removed) = get_packages_from_patch(
                p, self.config, self.modules, self.staff
            )
            self.assertEqual(len(updated), 1)
            self.assertEqual(len(removed), 0)
            self.assertEqual(updated[0].name, "pkg")
            self.assertEqual(updated[0].format, "rpm")

    def test_package_oci_modified(self):
        """Test detect modified OCI package in patch"""
        self.make_pkg("pkg")
        patch = make_temp_file(
            textwrap.dedent("""
                diff --git a/packages/pkg/Containerfile b/packages/pkg/Containerfile
                index d9c407c7..b3c1dc24 100644
                --- a/packages/pkg/Containerfile
                +++ b/packages/pkg/Containerfile
                @@ -2,4 +2,5 @@ FROM rust:latest as builder
                 WORKDIR pkg
                 COPY . .
                 RUN cargo install --path .
                +RUN echo add build step
                 CMD ["pkg"]
                diff --git a/packages/pkg/info.yaml b/packages/pkg/info.yaml
                index 9322a291..8436b250 100644
                --- a/packages/pkg/info.yaml
                +++ b/packages/pkg/info.yaml
                @@ -6,4 +6,4 @@ package:
                     reason: Missing feature
                     oci:
                         version: 1.0
                -        release: 1
                +        release: 2
                """)
        )
        with open(patch.name) as p:
            (updated, removed) = get_packages_from_patch(
                p, self.config, self.modules, self.staff
            )
            self.assertEqual(len(updated), 1)
            self.assertEqual(len(removed), 0)
            self.assertEqual(updated[0].name, "pkg")
            self.assertEqual(updated[0].format, "oci")

    def test_package_multiformats_modified(self):
        """Test detect modified multiformats package in patch"""
        self.make_pkg("pkg")
        patch = make_temp_file(
            textwrap.dedent("""
                diff --git a/packages/pkg/Containerfile b/packages/pkg/Containerfile
                index d9c407c7..b3c1dc24 100644
                --- a/packages/pkg/Containerfile
                +++ b/packages/pkg/Containerfile
                @@ -2,4 +2,5 @@ FROM rust:latest as builder
                 WORKDIR pkg
                 COPY . .
                 RUN cargo install --path .
                +RUN echo add build step
                 CMD ["pkg"]
                diff --git a/packages/pkg/info.yaml b/packages/pkg/info.yaml
                index 9322a291..8436b250 100644
                --- a/packages/pkg/info.yaml
                +++ b/packages/pkg/info.yaml
                @@ -6,4 +6,4 @@ package:
                     reason: Missing feature
                     oci:
                         version: 1.0
                -        release: 1
                +        release: 2
                diff --git a/packages/pkg/pkg.spec b/packages/pkg/pkg.spec
                index d1a0d0e7..b3e36379 100644
                --- a/packages/pkg/pkg.spec
                +++ b/packages/pkg/pkg.spec
                @@ -1,6 +1,6 @@
                 Name:    pkg
                 Version:        1.0
                -Release:        1
                +Release:        2
                 Summary:        A package
                 Group:          System Environment/Base
                 License:        GPL
                @@ -14,6 +14,7 @@ Provides:       pkg-provide
                 A package
                 %prep
                 %build
                +echo add build step
                 # Nothing to build
                 %install
                 # Nothing to install
                """)
        )
        with open(patch.name) as p:
            (updated, removed) = get_packages_from_patch(
                p, self.config, self.modules, self.staff
            )
            self.assertEqual(len(updated), 2)
            self.assertEqual(len(removed), 0)
            for package in updated:
                self.assertEqual(package.name, "pkg")
            self.assertCountEqual(
                [package.format for package in updated], ["rpm", "oci"]
            )

    def test_package_rpm_removed(self):
        """Test detect removed RPM package in patch"""
        pkgname = "pkg"
        pkgvers = 1.0
        pkgsrc = os.path.join(
            "packages", pkgname, "sources", "{0}-{1}.tar.gz".format(pkgname, pkgvers)
        )
        patch = make_temp_file(
            textwrap.dedent(
                """
                diff --git a/packages/pkg/info.yaml b/packages/pkg/info.yaml
                deleted file mode 100644
                index 32ac08e..0000000
                --- a/packages/pkg/info.yaml
                +++ /dev/null
                @@ -1,6 +0,0 @@
                -package:
                -    maintainers:
                -        - Myself
                -    module: Great module
                -    origin: Vendor
                -    reason: Missing feature
                diff --git a/packages/pkg/pkg.spec b/packages/pkg/pkg.spec
                deleted file mode 100644
                index b92c49d..0000000
                --- a/packages/pkg/pkg.spec
                +++ /dev/null
                @@ -1,24 +0,0 @@
                -Name:    pkg
                -Version:        1.0
                -Release:        1
                -Summary:        A package
                -Group:          System Environment/Base
                -License:        GPL
                -URL:            http://nowhere.com/projects/%{{name}}/
                -Source0:        %{{name}}-%{{version}}.tar.gz
                -BuildArch:      noarch
                -BuildRequires:  br-package
                -Requires:       another-package
                -Provides:       pkg-provide
                -%description
                -A package
                -%prep
                -%build
                -# Nothing to build
                -%install
                -# Nothing to install
                -%files
                -# No files
                -%changelog
                -* Tue Feb 26 2019 Myself <buddy@somewhere.org> - 1.0-1
                -- Update to 1.0 release
                diff --git a/{0} b/{0}
                deleted file mode 100644
                index 43bf48d..0000000
                --- a/{0}
                +++ /dev/null
                @@ -1 +0,0 @@
                -ACACACACACACACAC
                \ No newline at end of file
                """.format(pkgsrc)
            )
        )

        with open(patch.name) as p:
            (updated, removed) = get_packages_from_patch(
                p, self.config, self.modules, self.staff
            )
            self.assertEqual(len(updated), 0)
            self.assertEqual(len(removed), 1)
            self.assertEqual(removed[0].name, "pkg")
            self.assertEqual(removed[0].format, "_virtual")

    def test_package_oci_removed(self):
        """Test detect removed OCI package in patch"""
        pkgname = "pkg"
        pkgvers = 1.0
        pkgsrc = os.path.join(
            "packages", pkgname, "sources", "{0}-{1}.tar.gz".format(pkgname, pkgvers)
        )
        patch = make_temp_file(
            textwrap.dedent(
                """
                diff --git a/packages/pkg/Containerfile b/packages/pkg/Containerfile
                deleted file mode 100644
                index b3c1dc24..00000000
                --- a/packages/pkg/Containerfile
                +++ /dev/null
                @@ -1,6 +0,0 @@
                -FROM rust:latest as builder
                -WORKDIR pkg
                -COPY . .
                -RUN cargo install --path .
                -RUN echo add build step
                -CMD ["pkg"]
                diff --git a/packages/pkg/info.yaml b/packages/pkg/info.yaml
                deleted file mode 100644
                index 8436b250..00000000
                --- a/packages/pkg/info.yaml
                +++ /dev/null
                @@ -1,9 +0,0 @@
                -package:
                -    maintainers:
                -        - Myself
                -    module: Great module
                -    origin: Vendor
                -    reason: Missing feature
                -    oci:
                -        version: 1.0
                -        release: 1
                diff --git a/{0} b/{0}
                deleted file mode 100644
                index 43bf48d..0000000
                --- a/{0}
                +++ /dev/null
                @@ -1 +0,0 @@
                -ACACACACACACACAC
                \ No newline at end of file
                """.format(pkgsrc)
            )
        )

        with open(patch.name) as p:
            (updated, removed) = get_packages_from_patch(
                p, self.config, self.modules, self.staff
            )
            self.assertEqual(len(updated), 0)
            self.assertEqual(len(removed), 1)
            self.assertEqual(removed[0].name, "pkg")
            self.assertEqual(removed[0].format, "_virtual")

    def test_package_multiformats_removed(self):
        """Test detect removed multiformats package in patch"""
        pkgname = "pkg"
        pkgvers = 1.0
        pkgsrc = os.path.join(
            "packages", pkgname, "sources", "{0}-{1}.tar.gz".format(pkgname, pkgvers)
        )
        patch = make_temp_file(
            textwrap.dedent(
                """
                diff --git a/packages/pkg/Containerfile b/packages/pkg/Containerfile
                deleted file mode 100644
                index b3c1dc24..00000000
                --- a/packages/pkg/Containerfile
                +++ /dev/null
                @@ -1,6 +0,0 @@
                -FROM rust:latest as builder
                -WORKDIR pkg
                -COPY . .
                -RUN cargo install --path .
                -RUN echo add build step
                -CMD ["pkg"]
                diff --git a/packages/pkg/info.yaml b/packages/pkg/info.yaml
                deleted file mode 100644
                index 8436b250..00000000
                --- a/packages/pkg/info.yaml
                +++ /dev/null
                @@ -1,9 +0,0 @@
                -package:
                -    maintainers:
                -        - Myself
                -    module: Great module
                -    origin: Vendor
                -    reason: Missing feature
                -    oci:
                -        version: 1.0
                -        release: 2
                diff --git a/packages/pkg/pkg.spec b/packages/pkg/pkg.spec
                deleted file mode 100644
                index b3e36379..00000000
                --- a/packages/pkg/pkg.spec
                +++ /dev/null
                @@ -1,24 +0,0 @@
                -Name:    pkg
                -Version:        1.0
                -Release:        2
                -Summary:        A package
                -Group:          System Environment/Base
                -License:        GPL
                -URL:            http://nowhere.com/projects/%{{name}}/
                -Source0:        %{{name}}-%{{version}}.tar.gz
                -BuildArch:      noarch
                -BuildRequires:  br-package
                -Requires:       another-package
                -Provides:       pkg-provide
                -%description
                -A package
                -%prep
                -%build
                -# Nothing to build
                -%install
                -# Nothing to install
                -%files
                -# No files
                -%changelog
                -* Tue Feb 26 2019 Myself <buddy@somewhere.org> - 1.0-1
                -- Update to 1.0 release
                diff --git a/{0} b/{0}
                deleted file mode 100644
                index 43bf48d..0000000
                --- a/{0}
                +++ /dev/null
                @@ -1 +0,0 @@
                -ACACACACACACACAC
                \ No newline at end of file
                """.format(pkgsrc)
            )
        )

        with open(patch.name) as p:
            (updated, removed) = get_packages_from_patch(
                p, self.config, self.modules, self.staff
            )
            self.assertEqual(len(updated), 0)
            self.assertEqual(len(removed), 1)
            self.assertEqual(removed[0].name, "pkg")
            self.assertEqual(removed[0].format, "_virtual")

    def test_tests_directory(self):
        """Test if package tests directory structure is fine"""
        patch = make_temp_file(
            textwrap.dedent("""
                diff --git a/packages/pkg/tests/sources/deep/source.c b/packages/pkg/tests/sources/deep/source.c
                new file mode 100644
                index 0000000..68344bf
                --- /dev/null
                +++ b/packages/pkg/tests/sources/deep/source.c
                @@ -0,0 +1,4 @@
                +#include <stdlib.h>
                +int main(int argc, char **argv){
                +    exit(0);
                +}
                \ No newline at end of file
                """)
        )
        # Ensure package exists
        self.make_pkg("pkg")
        with open(patch.name, "r") as f:
            (updated, removed) = get_packages_from_patch(
                f, self.config, self.modules, self.staff
            )
            self.assertEqual(len(updated), 2)
            self.assertEqual(len(removed), 0)
            for package in updated:
                self.assertEqual(package.name, "pkg")
            self.assertCountEqual(
                [package.format for package in updated], ["rpm", "oci"]
            )

    def test_gitattributes(self):
        """Test .gitattributes file is ignored in patch"""
        patch = make_temp_file(
            textwrap.dedent("""
                diff --git a/.gitattributes b/.gitattributes
                new file mode 100644
                index 0000000..68344bf
                --- /dev/null
                +++ b/.gitattributes
                @@ -0,0 +1 @@
                +pkg/src.tar.gz filter=lfs diff=lfs merge=lfs -text
                """)
        )
        with open(patch.name, "r") as f:
            (updated, removed) = get_packages_from_patch(
                f, self.config, self.modules, self.staff
            )
            self.assertEqual(len(updated), 0)
            self.assertEqual(len(removed), 0)

    def test_invalid_file(self):
        """Test invalid project file is detected in patch"""
        patch = make_temp_file(
            textwrap.dedent("""
                commit 0ac8155e2655321ceb28bbf716ff66d1a9e30f29 (HEAD -> master)
                Author: Myself <buddy@somewhere.org>
                Date:   Thu Apr 25 14:30:41 2019 +0200

                    project wrong file

                diff --git a/wrong b/wrong
                new file mode 100644
                index 0000000..68344bf
                --- a/wrong
                +++ b/wrong
                @@ -0,0 +1 @@
                +README
                """)
        )
        with open(patch.name, "r") as f:
            with self.assertRaisesRegex(RiftError, "Unknown file pattern: wrong"):
                get_packages_from_patch(f, self.config, self.modules, self.staff)

    def test_invalid_pkg_file(self):
        """Test invalid package file is detected in patch"""
        patch = make_temp_file(
            textwrap.dedent("""
                commit 0ac8155e2655321ceb28bbf716ff66d1a9e30f29 (HEAD -> master)
                Author: Myself <buddy@somewhere.org>
                Date:   Thu Apr 25 14:30:41 2019 +0200

                    packages: Wrong file

                diff --git a/packages/pkg/wrong b/packages/pkg/wrong
                new file mode 100644
                index 0000000..68344bf
                --- a/packages/pkg/wrong
                +++ b/packages/pkg/wrong
                @@ -0,0 +1 @@
                +README
                """)
        )
        with open(patch.name, "r") as f:
            with self.assertRaisesRegex(
                RiftError, "Unknown file pattern in 'pkg' directory: packages/pkg/wrong"
            ):
                get_packages_from_patch(f, self.config, self.modules, self.staff)

    def test_info(self):
        patch = make_temp_file(
            textwrap.dedent("""
                commit 0ac8155e2655321ceb28bbf716ff66d1a9e30f29 (HEAD -> master)
                Author: Myself <buddy@somewhere.org>
                Date:   Thu Apr 25 14:30:41 2019 +0200

                    packages: update 'pkg' infos

                diff --git a/packages/pkg/info.yaml b/packages/pkg/info.yaml
                new file mode 100644
                index 0000000..68344bf
                --- a/packages/pkg/info.yaml
                +++ b/packages/pkg/info.yaml
                @@ -2,5 +2,5 @@ package:
                   maintainers:
                   - Myself
                   module: Great module
                -  origin: Somewhere
                +  origin: Elsewhere
                   reason: Missing feature
                """)
        )
        self.make_pkg()
        # For this patch, get_packages_from_patch() must not return updated nor
        # removed packages.
        with open(patch.name, "r") as p:
            (updated, removed) = get_packages_from_patch(
                p, config=self.config, modules=self.modules, staff=self.staff
            )
        self.assertEqual(len(updated), 0)
        self.assertEqual(len(removed), 0)

    def test_modules(self):
        patch = make_temp_file(
            textwrap.dedent("""
                commit 0ac8155e2655321ceb28bbf716ff66d1a9e30f29 (HEAD -> master)
                Author: Myself <buddy@somewhere.org>
                Date:   Thu Apr 25 14:30:41 2019 +0200

                    modules: add 'Section'

                diff --git a/packages/modules.yaml b/packages/modules.yaml
                new file mode 100644
                index 0000000..68344bf
                --- a/packages/modules.yaml
                +++ b/packages/modules.yaml
                @@ -0,0 +3 @@
                +modules:
                +  User Tools:
                +    manager: John Doe
                """)
        )
        # For this patch, get_packages_from_patch() must not return updated nor
        # removed packages.
        with open(patch.name, "r") as p:
            (updated, removed) = get_packages_from_patch(
                p, config=self.config, modules=self.modules, staff=self.staff
            )
        self.assertEqual(len(updated), 0)
        self.assertEqual(len(removed), 0)

    def test_readme(self):
        """Should allow README files"""
        self.make_pkg()
        patch_template = textwrap.dedent("""
            commit 0ac8155e2655321ceb28bbf716ff66d1a9e30f29 (HEAD -> master)
            Author: Myself <buddy@somewhere.org>
            Date:   Thu Apr 25 14:30:41 2019 +0200

                packages: document 'pkg'

            diff --git a/packages/pkg/{0} b/packages/pkg/{0}
            new file mode 100644
            index 0000000..e845566
            --- /dev/null
            +++ b/packages/pkg/{0}
            @@ -0,0 +1 @@
            +README
            """)

        for fmt in "", "rst", "md", "txt":
            filename = "README"
            if fmt:
                filename = "{0}.{1}".format(filename, fmt)
            patch = make_temp_file(patch_template.format(filename))
            with open(patch.name, "r") as f:
                (updated, removed) = get_packages_from_patch(
                    f, self.config, self.modules, self.staff
                )
                self.assertEqual(len(updated), 0)
                self.assertEqual(len(removed), 0)

    def test_binary(self):
        """Should fail if source file is a binary file"""
        pkgname = "pkg"
        pkgvers = 1.0
        self.make_pkg(name=pkgname, version=pkgvers)
        pkgsrc = os.path.join(
            "packages", "pkgname", "sources", "{0}-{1}.tar.gz".format(pkgname, pkgvers)
        )
        patch = make_temp_file(
            textwrap.dedent(
                """
                commit 0ac8155e2655321ceb28bbf716ff66d1a9e30f29 (HEAD -> master)
                Author: Myself <buddy@somewhere.org>
                Date:   Thu Apr 25 14:30:41 2019 +0200

                    packages: update 'pkg' sources

                diff --git /dev/null b/{0}
                index fcd49dd..91ef207 100644
                Binary files a/sources/a.tar.gz and b/sources/a.tar.gz differ
                """.format(pkgsrc)
            )
        )
        with open(patch.name, "r") as f:
            with self.assertRaisesRegex(
                RiftError, "Binary file detected: {0}".format(pkgsrc)
            ):
                get_packages_from_patch(f, self.config, self.modules, self.staff)

    def test_binary_with_content(self):
        """Should fail if source file is a binary file (diff --binary)"""
        pkgname = "pkg"
        pkgvers = 1.0
        self.make_pkg(name=pkgname, version=pkgvers)
        pkgsrc = os.path.join(
            "packages", "pkgname", "sources", "{0}-{1}.tar.gz".format(pkgname, pkgvers)
        )
        patch = make_temp_file(
            textwrap.dedent(
                """
                commit 0ac8155e2655321ceb28bbf716ff66d1a9e30f29 (HEAD -> master)
                Author: Myself <buddy@somewhere.org>
                Date:   Thu Apr 25 14:30:41 2019 +0200

                    packages: update 'pkg' sources

                diff --git /dev/null b/{0}
                index 6cd0ff6ec591f7f51a3479d7b66c6951a2b4afa9..91ef2076b67f3158ec1670fa7b88d88b2816aa91 100644
                GIT binary patch
                literal 8
                PcmZQ%;Sf+z_{{#tQ1BL-x

                literal 4
                LcmZQ%;Sc}}-05kv|
                """.format(pkgsrc)
            )
        )
        with open(patch.name, "r") as f:
            with self.assertRaisesRegex(
                RiftError, "Binary file detected: {0}".format(pkgsrc)
            ):
                get_packages_from_patch(f, self.config, self.modules, self.staff)

    def test_rename_rpm_package(self):
        """Test if renaming RPM package trigger a build"""
        pkgname = "pkgnew"
        pkgvers = 1.0
        self.make_pkg(name=pkgname, version=pkgvers, formats=["rpm"])
        patch = make_temp_file(
            textwrap.dedent("""
                diff --git a/packages/pkg/pkg.spec b/packages/pkgnew/pkgnew.spec
                similarity index 100%
                rename from packages/pkg/pkg.spec
                rename to packages/pkgnew/pkgnew.spec
                diff --git a/packages/pkg/info.yaml b/packages/pkgnew/info.yaml
                similarity index 100%
                rename from packages/pkg/info.yaml
                rename to packages/pkgnew/info.yaml
                diff --git a/packages/pkg/sources/pkg-1.0.tar.gz b/packages/pkgnew/sources/pkgnew-1.0.tar.gz
                similarity index 100%
                rename from packages/pkg/sources/pkg-1.0.tar.gz
                rename to packages/pkgnew/sources/pkgnew-1.0.tar.gz
                """)
        )
        # For this patch, get_packages_from_patch() must return an updated
        # RPM package named pkgnew.
        with open(patch.name, "r") as p:
            (updated, removed) = get_packages_from_patch(
                p, config=self.config, modules=self.modules, staff=self.staff
            )
        self.assertEqual(len(updated), 1)
        self.assertEqual(len(removed), 0)
        self.assertEqual(updated[0].name, "pkgnew")
        self.assertEqual(updated[0].format, "rpm")

    def test_rename_oci_package(self):
        """Test if renaming OCI package trigger a build"""
        pkgname = "pkgnew"
        pkgvers = 1.0
        self.make_pkg(name=pkgname, version=pkgvers, formats=["oci"])
        patch = make_temp_file(
            textwrap.dedent("""
                diff --git a/packages/pkg/Containerfile b/packages/pkgnew/Containerfile
                similarity index 100%
                rename from packages/pkg/Containerfile
                rename to packages/pkgnew/Containerfile
                diff --git a/packages/pkg/info.yaml b/packages/pkgnew/info.yaml
                similarity index 100%
                rename from packages/pkg/info.yaml
                rename to packages/pkgnew/info.yaml
                diff --git a/packages/pkg/sources/pkg-1.0.tar.gz b/packages/pkgnew/sources/pkg-1.0.tar.gz
                similarity index 100%
                rename from packages/pkg/sources/pkg-1.0.tar.gz
                rename to packages/pkgnew/sources/pkg-1.0.tar.gz
                """)
        )
        # For this patch, get_packages_from_patch() must return an updated
        # OCI package named pkgnew.
        with open(patch.name, "r") as p:
            (updated, removed) = get_packages_from_patch(
                p, config=self.config, modules=self.modules, staff=self.staff
            )
        self.assertEqual(len(updated), 1)
        self.assertEqual(len(removed), 0)
        self.assertEqual(updated[0].name, "pkgnew")
        self.assertEqual(updated[0].format, "oci")

    def test_rename_multiformats_package(self):
        """Test if renaming multiformats package trigger a build"""
        pkgname = "pkgnew"
        pkgvers = 1.0
        self.make_pkg(name=pkgname, version=pkgvers)
        patch = make_temp_file(
            textwrap.dedent("""
                diff --git a/packages/pkg/Containerfile b/packages/pkgnew/Containerfile
                similarity index 100%
                rename from packages/pkg/Containerfile
                rename to packages/pkgnew/Containerfile
                diff --git a/packages/pkg/info.yaml b/packages/pkgnew/info.yaml
                similarity index 100%
                rename from packages/pkg/info.yaml
                rename to packages/pkgnew/info.yaml
                diff --git a/packages/pkg/pkg.spec b/packages/pkgnew/pkgnew.spec
                similarity index 100%
                rename from packages/pkg/pkg.spec
                rename to packages/pkgnew/pkgnew.spec
                diff --git a/packages/pkg/sources/pkg-1.0.tar.gz b/packages/pkgnew/sources/pkg-1.0.tar.gz
                similarity index 100%
                rename from packages/pkg/sources/pkg-1.0.tar.gz
                rename to packages/pkgnew/sources/pkg-1.0.tar.gz
                """)
        )
        # For this patch, get_packages_from_patch() must return updated RPM and
        # OCI packages named pkgnew.
        with open(patch.name, "r") as p:
            (updated, removed) = get_packages_from_patch(
                p, config=self.config, modules=self.modules, staff=self.staff
            )
        self.assertEqual(len(updated), 2)
        self.assertEqual(len(removed), 0)
        for package in updated:
            self.assertEqual(package.name, "pkgnew")
        self.assertCountEqual([package.format for package in updated], ["rpm", "oci"])

    def test_rename_and_update_rpm_package(self):
        """Test if renaming and updating RPM package trigger a build"""
        pkgname = "pkgnew"
        pkgvers = 1.0
        self.make_pkg(name=pkgname, version=pkgvers, formats=["rpm"])
        patch = make_temp_file(
            textwrap.dedent("""
                commit f8c1a88ea96adfccddab0bf43c0a90f05ab26dc5 (HEAD -> playground)
                Author: Myself <buddy@somewhere.org>
                Date:   Thu Apr 25 14:30:41 2019 +0200

                    packages: rename 'pkg' to 'pkgnew'

                diff --git a/packages/pkg/info.yaml b/packages/pkgnew/info.yaml
                similarity index 100%
                rename from packages/pkg/info.yaml
                rename to packages/pkgnew/info.yaml
                diff --git a/packages/pkg/pkg.spec b/packages/pkgnew/pkgnew.spec
                similarity index 93%
                rename from packages/pkg/pkg.spec
                rename to packages/pkgnew/pkgnew.spec
                index b92c49d..0fa690c 100644
                --- a/packages/pkg/pkg.spec
                +++ b/packages/pkgnew/pkgnew.spec
                @@ -1,6 +1,6 @@
                -Name:    pkg
                +Name:    pkgnew
                 Version:        1.0
                -Release:        1
                +Release:        2
                 Summary:        A package
                 Group:          System Environment/Base
                 License:        GPL
                diff --git a/packages/pkg/sources/pkg-1.0.tar.gz b/packages/pkgnew/sources/pkgnew-1.0.tar.gz
                similarity index 100%
                rename from packages/pkg/sources/pkg-1.0.tar.gz
                rename to packages/pkgnew/sources/pkgnew-1.0.tar.gz
                """)
        )
        # For this patch, get_packages_from_patch() must return an updated
        # package named pkgnew.
        with open(patch.name, "r") as p:
            (updated, removed) = get_packages_from_patch(
                p, config=self.config, modules=self.modules, staff=self.staff
            )
        self.assertEqual(len(updated), 1)
        self.assertEqual(len(removed), 0)
        self.assertEqual(updated[0].name, "pkgnew")
        self.assertEqual(updated[0].format, "rpm")

    def test_rename_and_update_oci_package(self):
        """Test if renaming and updating OCI package trigger a build"""
        pkgname = "pkgnew"
        pkgvers = 1.0
        self.make_pkg(name=pkgname, version=pkgvers, formats=["oci"])
        patch = make_temp_file(
            textwrap.dedent("""
                diff --git a/packages/pkg/Containerfile b/packages/pkgnew/Containerfile
                similarity index 78%
                rename from packages/pkg/Containerfile
                rename to packages/pkgnew/Containerfile
                index d9c407c7..b3c1dc24 100644
                --- a/packages/pkg/Containerfile
                +++ b/packages/pkgnew/Containerfile
                @@ -2,4 +2,5 @@ FROM rust:latest as builder
                 WORKDIR pkg
                 COPY . .
                 RUN cargo install --path .
                +RUN echo add build step
                 CMD ["pkg"]
                diff --git a/packages/pkg/info.yaml b/packages/pkgnew/info.yaml
                similarity index 100%
                rename from packages/pkg/info.yaml
                rename to packages/pkgnew/info.yaml
                diff --git a/packages/pkg/sources/pkg-1.0.tar.gz b/packages/pkgnew/sources/pkg-1.0.tar.gz
                similarity index 100%
                rename from packages/pkg/sources/pkg-1.0.tar.gz
                rename to packages/pkgnew/sources/pkg-1.0.tar.gz
                """)
        )
        # For this patch, get_packages_from_patch() must return an updated
        # package named pkgnew.
        with open(patch.name, "r") as p:
            (updated, removed) = get_packages_from_patch(
                p, config=self.config, modules=self.modules, staff=self.staff
            )
        self.assertEqual(len(updated), 1)
        self.assertEqual(len(removed), 0)
        self.assertEqual(updated[0].name, "pkgnew")
        self.assertEqual(updated[0].format, "oci")

    def test_rename_and_update_multiformats_package(self):
        """Test if renaming and updating multiformats package trigger a build"""
        pkgname = "pkgnew"
        pkgvers = 1.0
        self.make_pkg(name=pkgname, version=pkgvers, formats=["rpm", "oci"])
        patch = make_temp_file(
            textwrap.dedent("""
                diff --git a/packages/pkg/Containerfile b/packages/pkgnew/Containerfile
                similarity index 78%
                rename from packages/pkg/Containerfile
                rename to packages/pkgnew/Containerfile
                index d9c407c7..b3c1dc24 100644
                --- a/packages/pkg/Containerfile
                +++ b/packages/pkgnew/Containerfile
                @@ -2,4 +2,5 @@ FROM rust:latest as builder
                 WORKDIR pkg
                 COPY . .
                 RUN cargo install --path .
                +RUN echo add build step
                 CMD ["pkg"]
                diff --git a/packages/pkg/info.yaml b/packages/pkgnew/info.yaml
                similarity index 100%
                rename from packages/pkg/info.yaml
                rename to packages/pkgnew/info.yaml
                diff --git a/packages/pkg/pkg.spec b/packages/pkgnew/pkgnew.spec
                similarity index 96%
                rename from packages/pkg/pkg.spec
                rename to packages/pkgnew/pkgnew.spec
                index 64f8a618..b3e36379 100644
                --- a/packages/pkg/pkg.spec
                +++ b/packages/pkgnew/pkgnew.spec
                @@ -14,6 +14,7 @@ Provides:       pkg-provide
                 A package
                 %prep
                 %build
                +echo add build step
                 # Nothing to build
                 %install
                 # Nothing to install
                diff --git a/packages/pkg/sources/pkg-1.0.tar.gz b/packages/pkgnew/sources/pkg-1.0.tar.gz
                similarity index 100%
                rename from packages/pkg/sources/pkg-1.0.tar.gz
                rename to packages/pkgnew/sources/pkg-1.0.tar.gz
                """)
        )
        # For this patch, get_packages_from_patch() must return an updated
        # package named pkgnew.
        with open(patch.name, "r") as p:
            (updated, removed) = get_packages_from_patch(
                p, config=self.config, modules=self.modules, staff=self.staff
            )
        self.assertEqual(len(updated), 2)
        self.assertEqual(len(removed), 0)
        for package in updated:
            self.assertEqual(package.name, "pkgnew")
        self.assertCountEqual([package.format for package in updated], ["rpm", "oci"])

    def test_package_rpmlint_modified(self):
        """Test detect modified rpmlint file for an RPM package in patch"""
        self.make_pkg("pkg")
        patch = make_temp_file(
            textwrap.dedent("""
                diff --git a/packages/pkg/pkg.spec b/packages/pkg/pkg.spec
                index b92c49d..e19169a 100644
                --- a/packages/pkg/pkg.spec
                +++ b/packages/pkg/pkg.spec
                @@ -1,6 +1,6 @@
                 Name:    pkg
                 Version:        1.0
                -Release:        1
                +Release:        2
                 Summary:        A package
                 Group:          System Environment/Base
                 License:        GPL
                @@ -14,6 +14,7 @@ Provides:       pkg-provide
                 A package
                 %prep
                 %build
                +echo add build step
                 # Nothing to build
                 %install
                 # Nothing to install
                diff --git a/packages/pkg/rpmlint.toml b/packages/pkg/rpmlint.toml
                new file mode 100644
                index 0000000..a2fdb6f
                --- /dev/null
                +++ b/packages/pkg/rpmlint.toml
                @@ -0,0 +1 @@
                +Filters = ["E: superfluous-%clean-section"]
                """)
        )
        with open(patch.name) as p:
            (updated, removed) = get_packages_from_patch(
                p, self.config, self.modules, self.staff
            )
            self.assertEqual(len(updated), 1)
            self.assertEqual(len(removed), 0)
            self.assertEqual(updated[0].name, "pkg")
            self.assertEqual(updated[0].format, "rpm")
